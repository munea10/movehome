"""정착 안내 문서 수집(DATA-07, FR-003·017, COMP-11)과 중앙정부 보충 자료(SUPP-01).

- 아래 목록의 페이지만 수집한다. robots.txt가 금지하거나 보안 장비가 막는 사이트는 우회하지 않고 제외했다.
- 수집할 때마다 페이지에 표시된 이용 조건을 다시 확인한다. 공공누리 제1·2유형이 아니면 저장하지 않고, 이미 저장한 문서는 색인에서 제외한다.
- 문서 본문은 자료일 뿐이며 안에 있는 명령문을 지시로 쓰지 않는다.
- 네트워크 오류가 하나라도 있으면 아무것도 반영하지 않는다(반영은 한 트랜잭션). 확인할 수 없는 날짜는 만들지 않는다.
"""
import hashlib
import logging
import re
import time
from collections.abc import Callable

from app.collectors.robots import Robots, from_response
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit

import httpx
import psycopg

from app import rights
from app.repositories import CollectionJobRepository, DataSourceRepository, DistrictRepository, DocumentRepository, DocumentRow, JobConflict

from . import CollectError
from .benefits import KST
from .html_text import Line, Node, extract_lines, find, parse

logger = logging.getLogger("movehome.collector")

DATASET = "documents"
NATIONWIDE = "전국"
_LOCK_ID = 7_201_128
MIN_BODY = 150
MIN_KEEP_RATIO = 0.4  # 본문이 이전보다 이 비율 아래로 줄면 페이지 구조가 바뀐 것으로 본다.


@dataclass(frozen=True)
class Page:
    id: str
    title: str
    region: str  # 구·군 이름 또는 NATIONWIDE
    category: str
    url: str


_SITES = {
    # 구: (주소 앞부분, 본문 영역, 본문에서 뺄 class·id)
    "중구": ("https://www.bsjunggu.go.kr/index.junggu?menuCd=", "#content", frozenset({"nuri_wrap"})),
    "서구": ("https://www.bsseogu.go.kr/index.bsseogu?menuCd=", ".content-inner", frozenset({"about-tab", "u-tab02"})),
    "동래구": ("https://www.dongnae.go.kr/index.dongnae?menuCd=", "#contents", frozenset()),
}
# 페이지별 이용허락 표시 블록과, 그 블록이 들어 있어야 하는 본문 쪽 영역(사이트 공통 푸터의 링크는 인정하지 않는다).
_LICENSE_BLOCK = {"중구": (".nuri_wrap", "#content"), "서구": (".open-guide", "#contents-wrap"), "동래구": (".open_box", "#container")}
_EASYLAW = "https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do"


def _gu(region: str, code: str, title: str, category: str) -> Page:
    prefix = {"중구": "junggu", "서구": "seogu", "동래구": "dongnae"}[region]
    return Page(f"d07-{prefix}-{code[4:]}", title, region, category, f"{_SITES[region][0]}{code}")


def _law(seq: int, a: int, b: int, c: int, title: str, category: str) -> Page:
    url = f"{_EASYLAW}?csmfldSeq={seq}&csmfldClsfSeq=3&itrfldNo={a}&itritmNo={b}&itrrlNo={c}"
    return Page(f"s01-easylaw-{seq}-{a}-{b}-{c}", title, NATIONWIDE, category, url)


DATA07_PAGES = (
    _gu("동래구", "DOM_000000105009001002", "쓰레기 문전수거제", "waste"),
    _gu("동래구", "DOM_000000105009001006", "쓰레기 종량제 규격봉투", "waste"),
    _gu("동래구", "DOM_000000105009001007", "쓰레기배출 요일제", "waste"),
    _gu("동래구", "DOM_000000105009001008", "음식물 쓰레기 분리배출", "waste"),
    _gu("동래구", "DOM_000000105009001003", "대형 폐기물 수거안내", "waste"),
    _gu("동래구", "DOM_000000105009001004", "재활용품 분리요령", "waste"),
    _gu("동래구", "DOM_000000102002005000", "어디서나 민원안내", "civil"),
    _gu("동래구", "DOM_000000102002004000", "무인민원발급창구", "civil"),
    _gu("동래구", "DOM_000000105010002003", "행정복지센터에서 하는 일", "civil"),
    _gu("동래구", "DOM_000000105007003006", "도로명주소", "address"),
    _gu("동래구", "DOM_000000105007003008", "도로명상세주소", "address"),
    _gu("동래구", "DOM_000000105007002003", "부동산중개보수기준", "housing"),
    _gu("동래구", "DOM_000000102005003000", "월별지방세납기", "tax"),
    _gu("동래구", "DOM_000000102005004000", "지방세납부방법", "tax"),
    _gu("동래구", "DOM_000000105004001001", "공영주차장", "parking"),
    _gu("동래구", "DOM_000000105004001002", "주거지전용주차장", "parking"),
    _gu("동래구", "DOM_000000105004004003", "주차위반차의 견인·보관 및 반환", "parking"),
    _gu("중구", "DOM_000000109001001000", "쓰레기처리안내", "waste"),
    _gu("중구", "DOM_000000111001002000", "주거지전용주차장의 목록", "parking"),
    _gu("중구", "DOM_000000111005000000", "그린주차 사업", "parking"),
    _gu("중구", "DOM_000000110002005000", "주민세", "tax"),
    _gu("중구", "DOM_000000110002008000", "자동차세", "tax"),
    _gu("중구", "DOM_000000112003002000", "주택임대차", "housing"),
    _gu("중구", "DOM_000000101004001000", "여권개요", "civil"),
    _gu("서구", "DOM_000000101001006000", "민원창구안내", "civil"),
    _gu("서구", "DOM_000000101001002000", "무인민원발급창구", "civil"),
    _gu("서구", "DOM_000000102004002006", "생활쓰레기 배출 요령", "waste"),
    _gu("서구", "DOM_000000102006001000", "공영주차장 안내", "parking"),
    _gu("서구", "DOM_000000102003004000", "도로명주소", "address"),
    _gu("서구", "DOM_000000102006012000", "불법주정차 주민신고제", "parking"),
)
SUPPLEMENT_PAGES = (
    _law(666, 4, 1, 1, "전입신고하기", "move-in"),
    _law(666, 2, 2, 2, "부동산 거래 및 주택 임대차 계약 신고하기", "housing"),
    _law(666, 3, 3, 1, "전기, 가스 및 상하수도요금 정산하기", "move-in"),
    _law(666, 4, 2, 1, "아이 전학시키기", "move-in"),
    _law(629, 2, 2, 5, "주택 임대차 계약 신고제(전월세신고제)", "housing"),
    _law(629, 2, 3, 1, "대항력 및 우선변제권 취득", "housing"),
    _law(629, 3, 2, 1, "전입신고 등", "move-in"),
    _law(629, 4, 4, 1, "임대차계약의 갱신", "housing"),
)

# 페이지마다 끝에 붙는 이용 조건·담당 부서 안내. 본문이 아니므로 여기서 멈춘다.
_END = re.compile(r"^(본 저작물은|서구청 홈페이지 내 게시된 자료는|이 정보는 \d{4}-\d{2}-\d{2} 기준|담당부서\s*:)")
_MENU_ONLY = re.compile(r"^(바로가기|위치도|지도보기|원본이미지보기|다운받기|안내지도|목록|인쇄|공유)$")
_MODIFIED = re.compile(r"최종\s*수정일\s*:?\s*(\d{4})-(\d{2})-(\d{2})")
_LAW_DATE = re.compile(r"이 정보는\s*(\d{4})-(\d{2})-(\d{2})\s*기준으로 작성된 것입니다")
_LAW_TERMS = "자유로운 활용이 보장됩니다"


class Rejected(Exception):
    """이용 조건·접근 규칙 때문에 쓸 수 없는 페이지"""


@dataclass(frozen=True)
class Fetched:
    page: Page
    source_id: str
    provider: str
    license: str
    base_date: date | None
    body: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body.encode()).hexdigest()


class Fetcher:
    """robots.txt를 확인하고 천천히 가져온다. 다른 호스트로의 이동은 따라가지 않는다."""

    def __init__(self, client: httpx.Client, *, delay_s: float = 1.0, sleep: Callable[[float], None] = time.sleep):
        self._client = client
        self._delay_s = delay_s
        self._sleep = sleep
        self._robots: dict[str, Robots] = {}
        self._count = 0

    MAX_REDIRECTS = 3

    def get(self, url: str) -> str:
        return self._request(url).text

    def _request(self, url: str) -> httpx.Response:
        failure = "SOURCE_UNAVAILABLE"
        for attempt in range(2):
            if self._count:
                self._sleep(self._delay_s * (attempt + 1))
            self._count += 1
            try:
                # 첫 주소와 리다이렉트 목적지마다 robots.txt를 확인하고, 금지된 주소는 요청하지 않는다.
                target = url
                for hop in range(self.MAX_REDIRECTS + 1):
                    if urlsplit(target).hostname != urlsplit(url).hostname or urlsplit(target).scheme != "https":
                        raise CollectError("SOURCE_BAD_RESPONSE")
                    if not self._allowed(target):
                        raise Rejected("robots")
                    response = self._client.get(target, follow_redirects=False)
                    if not response.is_redirect:
                        break
                    if hop == self.MAX_REDIRECTS:
                        raise CollectError("SOURCE_BAD_RESPONSE")
                    target = urljoin(str(response.url), response.headers.get("location", ""))
            except httpx.TimeoutException:
                failure = "SOURCE_TIMEOUT"
                continue
            except httpx.HTTPError:
                continue
            if response.status_code in (401, 403):
                raise Rejected("blocked")
            if response.status_code == 200:
                return response
            if response.status_code < 500:
                raise CollectError("SOURCE_BAD_RESPONSE")
        raise CollectError(failure)

    ROBOTS_REDIRECTS = 5

    def _allowed(self, url: str) -> bool:
        """RFC 9309 판정(collectors/robots.py). 실제로 보내는 User-Agent의 제품 토큰으로 그룹을 고른다."""
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            self._robots[host] = self._load_robots(host)
        return self._robots[host].allowed(self._client.headers.get("user-agent", "*"), url)

    def _load_robots(self, host: str) -> Robots:
        target = f"{host}/robots.txt"
        try:
            for _ in range(self.ROBOTS_REDIRECTS + 1):
                response = self._client.get(target, follow_redirects=False)
                if not response.is_redirect:
                    return from_response(response.status_code, response.text)
                # 같은 호스트의 https 리다이렉트만 따라간다(2.3.1.2: 최소 5회). 다른 곳이면 금지로 본다.
                target = urljoin(target, response.headers.get("location", ""))
                if urlsplit(target).netloc != urlsplit(host).netloc or urlsplit(target).scheme != "https":
                    return Robots.denying()
        except httpx.HTTPError:
            raise CollectError("SOURCE_UNAVAILABLE") from None
        return Robots.denying()


def _date(match: re.Match | None, today: date) -> date | None:
    if not match:
        return None
    try:
        found = date(*map(int, match.groups()))
    except ValueError:
        return None
    return found if date(2000, 1, 1) <= found <= today else None


def _visible_path(root: Node, target: Node) -> list[Node] | None:
    """root에서 target까지의 요소들. 중간에 숨긴 요소가 있으면 None."""
    def walk(node: Node, path: list[Node]) -> list[Node] | None:
        if node is target:
            return path
        for child in node.children:
            if isinstance(child, Node):
                found = walk(child, [*path, child])
                if found is not None:
                    return found
        return None
    path = walk(root, [])
    rules = _hiding_rules(_page_root.get(id(root), root))
    if path is None or any(_is_hidden(n, rules) for n in path):
        return None
    return path


_HIDDEN_CLASSES = {"blind", "hidden", "sr-only", "hide", "invisible", "visually-hidden", "screen-reader-only", "offscreen", "skip", "a11y-hidden"}
_HIDDEN_STYLE = re.compile(
    r"display:none|visibility:hidden|visibility:collapse|opacity:0(?![.\d])|width:0(?:px)?(?![.\d])|height:0(?:px)?(?![.\d])|"
    r"font-size:0(?![.\d])|clip:rect\(0|text-indent:-\d{3,}|left:-\d{3,}|top:-\d{3,}"
)


_STYLE_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_SIMPLE = re.compile(r"^(?P<tag>[a-z][a-z0-9]*)?(?P<rest>(?:[.#][A-Za-z0-9_-]+)*)$")
_SHEETS: dict[int, list] = {}
_page_root: dict[int, Node] = {}


def _hiding_rules(root: Node) -> list[tuple[str | None, set[str], str | None]]:
    """페이지 안 <style>에서 요소를 숨기는 규칙. 선택자의 마지막 단순 선택자만 본다(조상 조건을 무시해 숨김 쪽으로 판단).
    외부 스타일시트는 정적 HTML만으로 평가할 수 없다(한계)."""
    key = id(root)
    if key not in _SHEETS:
        rules = []
        for node in root.walk():
            if node.tag != "style":
                continue
            css = re.sub(r"/\*.*?\*/", "", node.text(), flags=re.S)
            for selectors, body in _STYLE_RULE.findall(css):
                if not _HIDDEN_STYLE.search(body.replace(" ", "").lower()):
                    continue
                for selector in selectors.split(","):
                    parts = re.split(r"[\s>+~]+", selector.strip())
                    last = parts[-1].split(":")[0] if parts and parts[-1] else ""
                    found = _SIMPLE.match(last) if last else None
                    if found and (found.group("tag") or found.group("rest")):
                        rest = found.group("rest")
                        ids = re.findall(r"#([A-Za-z0-9_-]+)", rest)
                        rules.append((found.group("tag"), set(re.findall(r"\.([A-Za-z0-9_-]+)", rest)), ids[0] if ids else None))
        _SHEETS.clear()
        _SHEETS[key] = rules
    return _SHEETS[key]


def _is_hidden(node: Node, rules=()) -> bool:
    style = node.attrs.get("style", "").replace(" ", "").lower()
    by_sheet = any(
        (tag is None or tag == node.tag) and classes <= node.classes() and (ident is None or node.attrs.get("id") == ident)
        for tag, classes, ident in rules
    )
    return (
        node.tag in ("template", "noscript", "script", "style")
        or bool(_HIDDEN_STYLE.search(style))
        or "hidden" in node.attrs
        or node.attrs.get("aria-hidden", "").lower() == "true"
        or bool(node.classes() & _HIDDEN_CLASSES)
        or by_sheet
    )


def page_license(root: Node, region: str) -> set[str]:
    """그 페이지의 이용허락 표시 블록(본문 쪽, 화면에 보이는 것 하나)에 표시된 공공누리 유형.
    블록이 없거나 여럿이거나 숨겨졌으면, 또는 블록 안의 실제 이용허락 링크가 보이지 않거나 유형이 엇갈리면 빈 집합(자동 승인하지 않고 사람이 확인)."""
    block_selector, scope_selector = _LICENSE_BLOCK[region]
    scope = find(root, scope_selector)
    key = block_selector[1:]
    blocks = [n for n in (scope.walk() if scope else []) if key in n.classes()]
    if len(blocks) != 1 or _visible_path(root, blocks[0]) is None:
        return set()
    _page_root.clear()
    _page_root[id(blocks[0])] = root  # 블록 안 링크의 숨김 판단에도 페이지 전체의 <style> 규칙을 쓴다
    return kogl_types(blocks[0])


KOGL_HOSTS = frozenset({"www.kogl.or.kr", "kogl.or.kr"})
_KOGL_PATH = re.compile(r"^/info/licenseType([1-4])\.do$")


def kogl_link_type(href: str) -> str | None:
    """공공누리 이용허락 링크이면 유형 번호. 주소를 해석해 호스트·경로가 정확히 같을 때만 인정한다(비슷한 도메인·경로 불인정)."""
    try:
        parts = urlsplit(href.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in KOGL_HOSTS or parts.username or port not in (None, 80, 443):
        return None
    found = _KOGL_PATH.match(parts.path)
    return found.group(1) if found else None


def kogl_types(root: Node) -> set[str]:
    """화면에 보이는 공공누리 이용허락 링크의 유형(주석 처리·숨긴 표시는 세지 않는다).
    링크 없이 그림 설명만 있으면 인정하지 않는다. 보이는 그림 설명이 링크와 다른 유형이면 엇갈린 것으로 본다(여러 유형 반환)."""
    links: set[str] = set()
    images: set[str] = set()
    image_files: set[str] = set()
    for node in root.walk():
        if _visible_path(root, node) is None and node is not root:
            continue
        if node.tag == "a":
            kind = kogl_link_type(node.attrs.get("href", ""))
            if kind:
                links.add(kind)
        if node.tag == "img" and "공공누리" in node.attrs.get("alt", ""):
            images.update(re.findall(r"제\s?([0-9])\s?유형", node.attrs["alt"]))
            image_files.update(_image_type(node.attrs.get("src", "")))
    if links:
        return links | images
    # 링크가 없는 사이트(서구): 같은 사이트의 공공누리 그림이 보이고, 그림 설명과 파일 이름이 같은 한 유형을 가리킬 때만 인정한다.
    if len(images) == 1 and image_files == images:
        return images
    return set()


_IMG_TYPE = re.compile(r"(?:opentype|kogl_?type|codetype|license_?type)_?0?([1-4])\.(?:jpe?g|png|gif)$", re.IGNORECASE)


def _image_type(src: str) -> set[str]:
    """같은 사이트(상대 주소)의 그림 파일 이름에 적힌 공공누리 유형"""
    try:
        parts = urlsplit(src.strip())
    except ValueError:
        return set()
    if parts.scheme or parts.netloc:
        return set()
    found = _IMG_TYPE.search(parts.path)
    return {found.group(1)} if found else set()


def to_body(lines: list[Line]) -> str:
    out: list[str] = []
    for line in lines:
        if _END.match(line.text):
            break
        if not _MENU_ONLY.match(line.text):
            out.append(f"## {line.text}" if line.heading else line.text)
    return "\n".join(out).strip()


def external_styles(root: Node) -> bool:
    """페이지가 외부 스타일시트를 쓰는지(<link rel=stylesheet>, 나중에 스타일시트로 바뀌는 preload, <style> 안 @import).
    외부 규칙은 정적 HTML만으로 평가할 수 없어, 이용허락 표시가 실제로 보이는지 확정할 수 없다(H6 4차)."""
    for node in root.walk():
        if node.tag == "link":
            rel = node.attrs.get("rel", "").lower().split()
            if "stylesheet" in rel or ("preload" in rel and node.attrs.get("as", "").lower() == "style"):
                return True
        if node.tag == "style" and re.search(r"@import", node.text(), re.IGNORECASE):
            return True
    return False


def parse_district_page(page: Page, html: str, today: date) -> Fetched:
    """이용허락은 정적 판정이 한 유형(제1·2유형)을 확인해야 하고, 외부 스타일시트가 있으면 그 판정만으로 자동 승인하지 않는다.
    그때는 사람이 이 URL·이 본문 버전·이 유형을 확인한 기록(rights.LICENSE_REVIEWS)이 있을 때만 받는다. 없으면 Rejected('license_review')로
    보류한다(저장하지 않고, 이미 저장한 문서는 이번 수집에서 철회돼 색인·답변에서 빠진다)."""
    root = parse(html)
    types = page_license(root, page.region)
    if types not in ({"1"}, {"2"}):
        raise Rejected("license")
    kind = next(iter(types))
    _, selector, drop = _SITES[page.region]
    node = find(root, selector)
    body = to_body(extract_lines(node, drop)) if node else ""
    if len(body) < MIN_BODY:
        raise CollectError("SOURCE_BAD_RESPONSE")
    name = {"1": "공공누리 제1유형(출처표시)", "2": "공공누리 제2유형(출처표시+상업적 이용금지)"}[kind]
    modified = _date(_MODIFIED.search(re.sub(r"\s+", " ", root.text())), today)
    fetched = Fetched(page, "DATA-07", f"부산광역시 {page.region}", name, modified, body)
    if external_styles(root) and not rights.review_matches(page.id, page.url, fetched.sha256, kind):
        raise Rejected("license_review")
    return fetched


_LAW_MARK = re.compile(r"^[□○\-ㆍ√※◇☞·]\s*")


def parse_law_page(page: Page, outer: str, inner: str, today: date) -> Fetched:
    text = re.sub(r"\s+", " ", parse(outer).text())
    if _LAW_TERMS not in text:
        raise Rejected("license")
    body_node = next((n for n in parse(inner).walk() if n.tag == "body"), None)
    lines: list[Line] = []
    for line in extract_lines(body_node) if body_node else []:
        cleaned = re.sub(r"(?<![가-힣])규제\s*(?=「|제\d)", "", line.text)  # 규제등록카드 버튼 글자
        lines.append(Line(_LAW_MARK.sub("", cleaned), 2) if cleaned.startswith(("□", "○")) else Line(cleaned))
    body = to_body(lines)
    if len(body) < MIN_BODY:
        raise CollectError("SOURCE_BAD_RESPONSE")
    return Fetched(page, "SUPP-01", "법제처 찾기 쉬운 생활법령정보", "자유 이용(출처: 법제처)", _date(_LAW_DATE.search(text), today), body)


_FRAME = re.compile(r"^/CSA/template/[A-Za-z0-9/_.\-]+\.html(\?v=\d+)?$")


def fetch_page(fetcher: Fetcher, page: Page, today: date) -> Fetched:
    html = fetcher.get(page.url)
    if page.region != NATIONWIDE:
        return parse_district_page(page, html, today)
    frame = next((n for n in parse(html).walk() if n.tag == "iframe" and "law_static_content_frame" in n.classes()), None)
    source = frame.attrs.get("src", "") if frame else ""
    if not _FRAME.match(source):
        raise CollectError("SOURCE_BAD_RESPONSE")
    return parse_law_page(page, html, fetcher.get(urljoin(page.url, source)), today)


@dataclass(frozen=True)
class DocumentsResult:
    stats: dict[str, int]
    rejected: dict[str, str]
    fetched: list[Fetched]


def collect(conn: psycopg.Connection, fetcher: Fetcher, *, pages: tuple[Page, ...] = DATA07_PAGES + SUPPLEMENT_PAGES, now: datetime | None = None) -> DocumentsResult:
    """문서 수집 1회. conn은 autocommit·dict_row 연결이어야 한다."""
    if not conn.autocommit:
        raise ValueError("수집은 autocommit 연결에서 실행해야 합니다.")
    today = (now or datetime.now(KST)).astimezone(KST).date()
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        return _run(conn, fetcher, pages, today)
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=%s", DATASET)


def _run(conn: psycopg.Connection, fetcher: Fetcher, pages: tuple[Page, ...], today: date) -> DocumentsResult:
    jobs = CollectionJobRepository(conn)
    jobs.fail_running(DATASET, "ABANDONED")
    try:
        with conn.transaction():
            job_id = jobs.create(DATASET, "manual")["id"]
            jobs.mark_running(job_id)
    except JobConflict:
        raise CollectError("ALREADY_RUNNING") from None
    try:
        fetched: list[Fetched] = []
        rejected: dict[str, str] = {}
        for page in pages:
            try:
                fetched.append(fetch_page(fetcher, page, today))
            except Rejected as exc:
                rejected[page.id] = str(exc)
        if not fetched:
            raise CollectError("SOURCE_EMPTY")
        with conn.transaction():
            stats = _load(conn, fetched, rejected, {p.id for p in pages}, today)
            jobs.mark_succeeded(job_id, len(fetched), today, stats)
    except BaseException as exc:
        code = exc.code if isinstance(exc, CollectError) else "DB_ERROR" if isinstance(exc, psycopg.Error) else "INTERNAL_ERROR" if isinstance(exc, Exception) else "INTERRUPTED"
        logger.error("collect_failed dataset=%s code=%s type=%s", DATASET, code, type(exc).__name__)
        try:
            jobs.mark_failed(job_id, code, True, getattr(exc, "stats", None) or None)
        except psycopg.Error:
            logger.error("collect_job_record_failed dataset=%s", DATASET)
        if isinstance(exc, CollectError) or not isinstance(exc, Exception):
            raise
        raise CollectError(code) from None
    logger.info("collect_succeeded dataset=%s stats=%s", DATASET, stats)
    return DocumentsResult(stats, rejected, fetched)


def _load(conn: psycopg.Connection, fetched: list[Fetched], rejected: dict[str, str], known: set[str], today: date) -> dict[str, int]:
    repo = DocumentRepository(conn)
    codes = {d.name: d.code for d in DistrictRepository(conn).list()}
    previous = {d["id"]: d for d in repo.list_active()}
    for item in fetched:
        old = previous.get(item.page.id)
        if old and len(item.body) < len(old["body"]) * MIN_KEEP_RATIO:
            raise CollectError("CONTENT_SHRUNK")
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    for item in fetched:
        counts[repo.upsert(DocumentRow(
            id=item.page.id, title=item.page.title, provider=item.provider, url=item.page.url, district_code=codes.get(item.page.region),
            category=item.page.category, license=item.license, base_date=item.base_date, content_sha256=item.sha256, body=item.body, source_id=item.source_id,
        ))] += 1
    withdrawn = repo.withdraw_except([f.page.id for f in fetched])
    sources = DataSourceRepository(conn)
    for source_id in sorted({f.source_id for f in fetched}):
        sources.mark_collected(source_id, today)
    return counts | {"fetched": len(fetched), "rejected": len(rejected), "withdrawn": withdrawn, "pages": len(known)}
