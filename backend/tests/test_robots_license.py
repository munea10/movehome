"""H6: robots.txt RFC 9309 판정과 공공누리 이용허락 링크 확인. 합성 응답만 쓰며 실제 금지 경로는 요청하지 않는다."""
from datetime import date

import httpx
import pytest

from app.collectors.documents import Fetcher, Page, Rejected, fetch_page, kogl_link_type, parse_district_page
from app.collectors.robots import Robots, from_response, product_token

UA = "MoveHomeBot/1.0 (+contact)"


@pytest.mark.parametrize(
    ("robots", "path", "allowed"),
    [
        ("User-agent: *\nAllow: /\nDisallow: /closed", "/closed", False),  # Codex 재현: 순서상 먼저인 Allow에 가려지지 않는다
        ("User-agent: *\nAllow: /\nDisallow: /closed", "/closed/page?x=1", False),
        ("User-agent: *\nAllow: /\nDisallow: /closed", "/open", True),
        ("User-agent: *\nDisallow: /a\nAllow: /a/b", "/a/b/c", True),  # 더 긴 규칙
        ("User-agent: *\nDisallow: /a/b\nAllow: /a", "/a/b/c", False),
        ("User-agent: *\nDisallow: /p\nAllow: /p", "/p", True),  # 같은 길이면 allow
        ("User-agent: *\nDisallow: /*.pdf$", "/x/y.pdf", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/x/y.pdf?d=1", True),
        ("User-agent: *\nDisallow: /index*menuCd=DOM_0001", "/index.dongnae?menuCd=DOM_000100", False),
        ("User-agent: *\nDisallow: /%EB%AC%B8%EC%84%9C", "/문서/1", False),  # 퍼센트 인코딩 맞춤
        ("User-agent: *\nDisallow: /문서", "/%EB%AC%B8%EC%84%9C/1", False),
        ("User-agent: *\nDisallow:", "/anything", True),  # 빈 disallow
        ("User-agent: *\nDisallow: /", "/robots.txt", True),
        ("User-agent: other\nDisallow: /", "/x", True),  # 맞는 그룹이 없으면 허용
        ("User-agent: MoveHomeBot\nDisallow: /\n\nUser-agent: *\nAllow: /", "/x", False),  # 실제 UA 그룹 우선
        ("User-agent: movehomebot\nUser-agent: other\nDisallow: /private\n\nUser-agent: MoveHomeBot\nDisallow: /secret", "/secret", False),
        ("User-agent: movehomebot\nUser-agent: other\nDisallow: /private\n\nUser-agent: MoveHomeBot\nDisallow: /secret", "/private", False),
        ("User-agent: *\nDisallow: /\nUser-agent: MoveHomeBot\nAllow: /", "/x", True),
        ("# comment\nUser-agent: * # c\nDisallow: /c # c", "/c", False),
    ],
)
def test_rfc9309_rules(robots, path, allowed):
    assert Robots.parse(robots).allowed(UA, f"https://gu.test{path}") is allowed


def test_product_token():
    assert product_token(UA) == "movehomebot" and product_token("") == "*"


@pytest.mark.parametrize(("status", "text", "allowed"), [(404, "", True), (410, "", True), (403, "", False), (401, "", False), (429, "", False),
                                                        (500, "", False), (200, "<html>보안 장비 차단</html>", False)])
def test_robots_response_status(status, text, allowed):
    assert from_response(status, text).allowed(UA, "https://gu.test/x") is allowed


GU = ("<html><body><div id='container'><article id='contents'>" + "".join(f"<p>추가 안내 문장 {i}번은 충분히 긴 합성 문장입니다.</p>" for i in range(30))
      + "</article>{box}</div></body></html>")
PAGE = Page("d07-dongnae-x", "합성 문서", "동래구", "waste", "https://gu.test/index?menuCd=X")
GOOD = "https://www.kogl.or.kr/info/licenseType1.do"


def link(href, alt="공공누리 제1유형"):
    return f"<a href='{href}'><img alt='{alt}' src='x.png'></a>"


class Web:
    def __init__(self, robots, pages):
        self.robots, self.pages, self.log = robots, pages, []

    def __call__(self, request):
        self.log.append(request.url.path)
        if request.url.path == "/robots.txt":
            return self.robots if isinstance(self.robots, httpx.Response) else httpx.Response(200, text=self.robots)
        return self.pages.get(request.url.path, httpx.Response(404))


def fetcher(web):
    return Fetcher(httpx.Client(transport=httpx.MockTransport(web), headers={"user-agent": UA}), sleep=lambda s: None)


def test_closed_path_is_never_requested():
    web = Web("User-agent: *\nAllow: /\nDisallow: /closed", {"/index": httpx.Response(302, headers={"location": "/closed/x"})})
    with pytest.raises(Rejected):
        fetch_page(fetcher(web), PAGE, date(2026, 11, 26))
    assert "/closed/x" not in web.log


def test_robots_redirect_on_same_host_is_followed():
    web = Web(httpx.Response(301, headers={"location": "https://gu.test/real-robots.txt"}), {"/real-robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /")})
    with pytest.raises(Rejected):
        fetch_page(fetcher(web), PAGE, date(2026, 11, 26))
    assert "/index" not in web.log


def test_robots_redirect_to_other_host_is_denied():
    web = Web(httpx.Response(301, headers={"location": "https://other.test/robots.txt"}), {"/index": GU.format(box=f"<div class='open_box'>{link(GOOD)}</div>")})
    with pytest.raises(Rejected):
        fetch_page(fetcher(web), PAGE, date(2026, 11, 26))
    assert "/index" not in web.log


@pytest.mark.parametrize(
    "href",
    ["https://notkogl.or.kr/info/licenseType1.do", "https://www.kogl.or.kr.evil.test/info/licenseType1.do", "https://evil.test/www.kogl.or.kr/info/licenseType1.do",
     "https://www.kogl.or.kr/info/licenseType1.do.evil", "https://www.kogl.or.kr/x/info/licenseType1.do", "javascript:www.kogl.or.kr/info/licenseType1.do",
     "https://user@www.kogl.or.kr/info/licenseType1.do", "https://www.kogl.or.kr:8443/info/licenseType1.do", "https://www.kogl.or.kr/info/licenseType9.do",
     "https://www.kogl.or.kr:bad/info/licenseType1.do"],
)
def test_lookalike_license_links_are_not_accepted(href):
    """Codex 재현: notkogl.or.kr 유사 경로를 공공누리 이용허락으로 인정"""
    assert kogl_link_type(href) is None
    with pytest.raises(Rejected):
        parse_district_page(PAGE, GU.format(box=f"<div class='open_box'>{link(href)}</div>"), date(2026, 11, 26))


@pytest.mark.parametrize("href", [GOOD, "http://kogl.or.kr/info/licenseType1.do", "HTTPS://WWW.KOGL.OR.KR/info/licenseType1.do"])
def test_exact_license_links_are_accepted(href):
    assert kogl_link_type(href) == "1"
    assert "제1유형" in parse_district_page(PAGE, GU.format(box=f"<div class='open_box'>{link(href)}</div>"), date(2026, 11, 26)).license


@pytest.mark.parametrize(
    "box",
    [
        f"<div class='open_box'><span style='display:none'>{link(GOOD)}</span></div>",  # Codex 재현: 블록은 보이지만 링크가 숨겨짐
        f"<div class='open_box'><a href='{GOOD}' class='blind'>x</a></div>",
        f"<div class='open_box'><a href='{GOOD}' aria-hidden='true'>x</a></div>",
        f"<div class='open_box'><span style='opacity:0'>{link(GOOD)}</span></div>",
        f"<div class='open_box'><span style='position:absolute;left:-9999px'>{link(GOOD)}</span></div>",
        f"<div class='open_box'><span hidden>{link(GOOD)}</span></div>",
        "<div class='open_box'><img alt='공공누리 제1유형' src='x.png'></div>",  # 링크 없이 그림만
        f"<div class='open_box'>{link(GOOD)}{link('https://www.kogl.or.kr/info/licenseType4.do', '공공누리 제4유형')}</div>",  # 복수 유형
        f"<div class='open_box'>{link(GOOD, '공공누리 제4유형')}</div>",  # 링크와 설명이 엇갈림
    ],
)
def test_license_link_must_itself_be_visible_and_unambiguous(box):
    with pytest.raises(Rejected):
        parse_district_page(PAGE, GU.format(box=box), date(2026, 11, 26))


SEO = Page("d07-seogu-x", "합성", "서구", "waste", "https://gu.test/index?menuCd=X")
SEO_HTML = ("<html><body><div id='contents-wrap'><div class='content-inner'>" + "".join(f"<p>추가 안내 문장 {i}번은 충분히 긴 합성 문장입니다.</p>" for i in range(30))
            + "</div><div class='open-guide'>{img}</div></div></body></html>")


def test_site_image_mark_is_accepted_only_when_alt_and_file_agree():
    ok = "<img src='/img/portal/sub/img_opentype01.jpg' alt=\"본 저작물은 '공공누리' 제1유형:출처표시 조건에 따라 이용할 수 있습니다.\">"
    assert "제1유형" in parse_district_page(SEO, SEO_HTML.format(img=ok), date(2026, 11, 26)).license
    for bad in (
        "<img src='/img/portal/sub/img_opentype04.jpg' alt='공공누리 제1유형'>",  # 파일과 설명이 다름
        "<img src='https://evil.test/img_opentype01.jpg' alt='공공누리 제1유형'>",  # 다른 사이트 그림
        "<img src='/img/logo.png' alt='공공누리 제1유형'>",  # 파일 이름으로 확인할 수 없음
        "<img src='/img/img_opentype01.jpg' alt='공공누리 제1유형' style='display:none'>",
    ):
        with pytest.raises(Rejected):
            parse_district_page(SEO, SEO_HTML.format(img=bad), date(2026, 11, 26))


# ── 3차 재현(2026-11-27) ─────────────────────────────────────

@pytest.mark.parametrize(
    ("robots", "path", "allowed"),
    [
        ("User-agent: *\nDisallow: /private%2Fmanual\nAllow: /private/manual", "/private/manual", True),  # Codex 재현: 같은 경로로 정규화됨
        ("User-agent: *\nDisallow: /private%2Fmanual\nAllow: /private/manual", "/private%2Fmanual", False),
        ("User-agent: *\nDisallow: /a%2Ab", "/aXXb", True),  # Codex 재현: %2A가 와일드카드로 처리됨
        ("User-agent: *\nDisallow: /a%2Ab", "/a%2Ab", False),
        ("User-agent: *\nDisallow: /a*b", "/aXXb", False),  # 글자 그대로의 *는 와일드카드
        ("User-agent: *\nDisallow: /%7Euser", "/~user/x", False),  # 비예약 문자(~)의 인코딩은 같은 것으로 본다
        ("User-agent: *\nDisallow: /a%2fb", "/a%2Fb", False),  # 16진수 대소문자는 같은 것
    ],
)
def test_rfc9309_percent_encoding(robots, path, allowed):
    assert Robots.parse(robots).allowed(UA, f"https://gu.test{path}") is allowed


@pytest.mark.parametrize(
    "style",
    [".kogl-link { display: none }", "a.mark{visibility:hidden}", "#license a { opacity: 0 }", ".open_box .lnk, .x { display:none !important }"],
)
def test_license_link_hidden_by_page_css_is_rejected(style):
    """Codex 재현: CSS로 숨긴 이용허락 링크가 승인됐다."""
    box = f"<div class='open_box' id='license'><a class='kogl-link mark lnk' href='{GOOD}'><img alt='공공누리 제1유형' src='x.png'></a></div>"
    html = GU.format(box=box).replace("<body>", f"<head><style>{style}</style></head><body>")
    with pytest.raises(Rejected):
        parse_district_page(PAGE, html, date(2026, 11, 26))


def test_unrelated_css_does_not_reject():
    html = GU.format(box=f"<div class='open_box'>{link(GOOD)}</div>").replace("<body>", "<head><style>.banner{display:none} .x{color:red}</style></head><body>")
    assert "제1유형" in parse_district_page(PAGE, html, date(2026, 11, 26)).license


# ── 4차 재현(2026-11-28): 외부 스타일시트로 표시 여부를 확정할 수 없는 경우 ───────

from app import rights  # noqa: E402
from app.rights import LicenseReview  # noqa: E402

VISIBLE = GU.format(box=f"<div class='open_box'>{link(GOOD)}</div>")


def with_head(html: str, head: str) -> str:
    return html.replace("<body>", f"<head>{head}</head><body>")


@pytest.mark.parametrize(
    "head",
    [
        "<link rel='stylesheet' href='/css/site.css'>",  # Codex 재현: 외부 CSS가 있어도 제1유형 자동 승인
        "<link rel='STYLESHEET alternate' href='https://cdn.test/a.css'>",
        "<link rel='preload' as='style' href='/css/late.css' onload=\"this.rel='stylesheet'\">",
        "<style>@import url('/css/more.css');</style>",
        "<style>@IMPORT '/css/more.css';</style>",
    ],
)
def test_external_stylesheet_is_not_auto_approved(head):
    with pytest.raises(Rejected) as caught:
        parse_district_page(PAGE, with_head(VISIBLE, head), date(2026, 11, 26))
    assert str(caught.value) == "license_review"  # 수동 확인 대상(자동 승인도, 일반 거부도 아님)


def test_non_style_links_do_not_require_review():
    html = with_head(VISIBLE, "<link rel='icon' href='/favicon.ico'><link rel='canonical' href='https://gu.test/x'>")
    assert "제1유형" in parse_district_page(PAGE, html, date(2026, 11, 26)).license


def _review(fetched_sha: str, **overrides) -> LicenseReview:
    values = {"document_id": PAGE.id, "url": PAGE.url, "content_sha256": fetched_sha, "license_type": "1",
              "basis": "합성: 화면에서 본문 아래 공공누리 제1유형 표시와 링크를 확인", "reviewed_on": date(2026, 11, 28), "reviewer": "합성 검토자"}
    return LicenseReview(**(values | overrides))


def test_manual_review_must_match_url_version_and_type(monkeypatch):
    html = with_head(VISIBLE, "<link rel='stylesheet' href='/css/site.css'>")
    # 같은 페이지·본문의 버전(외부 CSS가 없을 때 만들어지는 본문과 같음)
    sha = parse_district_page(PAGE, VISIBLE, date(2026, 11, 26)).sha256
    monkeypatch.setattr(rights, "LICENSE_REVIEWS", {PAGE.id: _review(sha)})
    accepted = parse_district_page(PAGE, html, date(2026, 11, 26))
    assert "제1유형" in accepted.license and accepted.sha256 == sha
    for bad in (_review("0" * 64), _review(sha, url="https://gu.test/other"), _review(sha, license_type="2"), _review(sha, document_id="d07-other")):
        monkeypatch.setattr(rights, "LICENSE_REVIEWS", {PAGE.id: bad})
        with pytest.raises(Rejected) as caught:
            parse_district_page(PAGE, html, date(2026, 11, 26))
        assert str(caught.value) == "license_review"


def test_manual_review_cannot_override_static_rejection(monkeypatch):
    """사람 확인 기록은 '보이는지'만 확정한다. 정적 판정이 거부한 표시(숨김·유사 도메인·복수 유형)를 승인하지 못한다."""
    hidden = with_head(GU.format(box=f"<div class='open_box'><span style='display:none'>{link(GOOD)}</span></div>"), "<link rel='stylesheet' href='/a.css'>")
    lookalike = with_head(GU.format(box=f"<div class='open_box'>{link('https://notkogl.or.kr/info/licenseType1.do')}</div>"), "<link rel='stylesheet' href='/a.css'>")
    for html in (hidden, lookalike):
        monkeypatch.setattr(rights, "LICENSE_REVIEWS", {PAGE.id: _review("x" * 64)})
        with pytest.raises(Rejected) as caught:
            parse_district_page(PAGE, html, date(2026, 11, 26))
        assert str(caught.value) == "license"


def test_stored_documents_pending_review_are_not_usable_until_reviewed(monkeypatch):
    doc, sha = "d07-pending-x", "a" * 64
    monkeypatch.setattr(rights, "LICENSE_PENDING", {doc: "합성: 외부 스타일시트"})
    monkeypatch.setattr(rights, "LICENSE_REVIEWS", {})
    assert not rights.usable(doc, sha) and not rights.usable(doc)
    monkeypatch.setattr(rights, "LICENSE_REVIEWS", {doc: _review(sha, document_id=doc)})
    assert rights.usable(doc, sha)
    assert not rights.usable(doc, "b" * 64)  # 확인한 버전과 다른 저장 본문
    assert not rights.usable(doc)  # 버전을 모르면 허용하지 않는다
    assert rights.usable("d07-other-reviewed-not-needed", "c" * 64)
    for held in rights.HELD:
        assert not rights.usable(held, sha)  # 기존 보류 2건은 계속 제외
