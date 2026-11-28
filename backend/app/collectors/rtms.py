"""국토교통부 실거래가(RTMS) Open API XML 클라이언트(DATA-02 아파트 전월세).

공식 기술문서(아파트 전월세 실거래가 자료 기술문서 hwp, 서비스 시작 2024-07-17, B 확보·2026-11-28 대조)
- 요청: REST GET https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent
  serviceKey(필수, URL Encode), LAWD_CD(필수, 법정동코드 앞 5자리), DEAL_YMD(필수, 계약 연월 6자리), pageNo·numOfRows(선택)
- 정상 응답: XML header/resultCode '000', resultMsg 'OK', body/items/item, numOfRows, pageNo, totalCount.
- 페이지당 최대 건수는 문서에 규정이 없다. 요청 값을 정해 두지 않고, 서버가 돌려준 numOfRows·totalCount와 행 수로만 완전성을 판단한다.
- 원천 갱신 일 1회, 초당 최대 30 TPS. 무료, 이용허락범위 제한 없음, 자동승인, 개발계정 트래픽 10,000(포털 페이지).
- 오류 코드(문서): 01 Application, 02 DB, 03 No Data, 04 HTTP, 05 Time Out, 10 서비스키 누락, 11 필수 파라미터 누락, 12 서비스 없음·폐기,
  20 접근 거부, 22 일일 요청 제한 초과, 30 미등록 키·인코딩 오류, 31 만료 키, 32 미등록 도메인·IP.
  실제로는 게이트웨이가 HTTP 200 + <OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>로 주는 경우가 있어(2026-11-28 04 응답)
  header/resultCode와 같은 표로 해석한다. 04의 실제 원인은 응답만으로 확정하지 않는다.

인증키가 쿼리 문자열에 들어가므로 URL·예외 메시지·응답 원문을 로그나 오류에 남기지 않는다. 리다이렉트를 따라가지 않는다.
XML은 DTD·엔터티 선언을 거부한 뒤 파싱한다(외부 엔터티·엔터티 확장 공격 방지).
"""
import hashlib
import http.client
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import SecretStr

from . import CollectError
from .odcloud import _NoRedirect, _plain_key

logger = logging.getLogger("movehome.collector")

BASE_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"
MAX_BODY = 20 * 1024 * 1024
SUCCESS_CODE = "000"  # 기술문서의 정상 코드. 문서에 없는 '00' 등은 정상으로 보지 않는다.
NO_DATA_CODE = "03"  # No Data 오류 코드. 정상 0건('000' + totalCount 0)과 구분해 기록한다(rent.load 참고).
_LAWD = re.compile(r"26[0-9]{3}")
_YMD = re.compile(r"(20[0-9]{2})(0[1-9]|1[0-2])")
_DTD = re.compile(rb"<!(DOCTYPE|ENTITY)", re.IGNORECASE)
USER_AGENT = "MoveHome-DataCollector/0.1"

# 결과 코드(기술문서 + 포털 게이트웨이 안내) → (고정 실패 코드, 재시도 여부). header/resultCode와 cmmMsgHeader/returnReasonCode 공통.
RESULT_CODES = {
    "01": ("SOURCE_UNAVAILABLE", True),   # Application Error
    "02": ("SOURCE_UNAVAILABLE", True),   # DB Error
    "04": ("SOURCE_UNAVAILABLE", True),   # HTTP Error(문서: 제공기관 서비스 상태가 원활하지 않은 경우. 원인은 확정하지 않음)
    "05": ("SOURCE_TIMEOUT", True),       # Service Time Out
    "10": ("SOURCE_BAD_REQUEST", False),  # 서비스키 누락(문서) / 잘못된 요청 파라미터(포털)
    "11": ("SOURCE_BAD_REQUEST", False),  # 필수 요청 파라미터 누락
    "12": ("SOURCE_NOT_FOUND", False),    # 서비스 없음 또는 폐기
    "20": ("AUTH_DENIED", False),         # 서비스 접근 거부(활용 미승인 포함)
    "22": ("SOURCE_QUOTA", False),        # 일일 요청 제한 초과: 같은 날에는 다시 시도해도 실패한다.
    "23": ("SOURCE_QUOTA", True),         # 초당 요청 제한 초과(포털): 잠시 뒤 다시 시도한다.
    "29": ("SOURCE_BLOCKED", False),      # 차단된 IP(포털)
    "30": ("AUTH_FAILED", False),         # 등록되지 않은 서비스키 또는 인코딩 오류
    "31": ("AUTH_EXPIRED", False),        # 만료된 서비스키
    "32": ("AUTH_ORIGIN_DENIED", False),  # 등록되지 않은 도메인 또는 IP
}


def _code_error(code: str | None) -> CollectError:
    name, retry = RESULT_CODES.get(code or "", ("SOURCE_ERROR", False))
    return (_Retryable if retry else CollectError)(name, {"result_code": int(code) if code and code.isdigit() else -1})


class _Retryable(CollectError):
    pass


@dataclass(frozen=True)
class Partition:
    """(구·군, 계약 연월) 한 묶음의 원천 행 전체. items는 항목 이름 → 원문 문자열."""
    lawd_cd: str
    deal_ymd: str
    total: int
    items: list[dict[str, str]]
    pages: int
    result_code: str = SUCCESS_CODE  # '03'이면 No Data 코드로 응답한 0건


def parse_xml(raw: bytes) -> ET.Element:
    if len(raw) > MAX_BODY:
        raise CollectError("SOURCE_BAD_RESPONSE")
    if _DTD.search(raw):
        raise CollectError("SOURCE_BAD_RESPONSE")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise CollectError("SOURCE_BAD_RESPONSE") from None


def _text(node: ET.Element | None) -> str | None:
    return None if node is None else (node.text or "").strip()


def _count(value: str | None) -> int | None:
    return int(value) if value is not None and value.isdigit() and len(value) <= 9 else None


@dataclass(frozen=True)
class Page:
    total: int
    size: int
    page_no: int
    items: list[dict[str, str]]
    result_code: str = SUCCESS_CODE


def result_code(root: ET.Element) -> str | None:
    """정상 응답은 header/resultCode, 게이트웨이 오류는 cmmMsgHeader/returnReasonCode."""
    if root.tag == "OpenAPI_ServiceResponse":
        return _text(root.find("cmmMsgHeader/returnReasonCode"))
    if root.tag == "response":
        return _text(root.find("header/resultCode"))
    raise CollectError("SOURCE_BAD_RESPONSE")


def parse_page(raw: bytes) -> Page:
    root = parse_xml(raw)
    code = result_code(root)
    if code == NO_DATA_CODE:
        return Page(0, 0, 0, [], NO_DATA_CODE)
    if code != SUCCESS_CODE or root.tag != "response":
        raise _code_error(code)
    body = root.find("body")
    if body is None:
        raise CollectError("SOURCE_BAD_RESPONSE")
    total, size, page_no = (_count(_text(body.find(n))) for n in ("totalCount", "numOfRows", "pageNo"))
    if total is None:
        raise CollectError("SOURCE_BAD_RESPONSE")
    items_node = body.find("items")
    if items_node is None and total > 0:
        raise CollectError("SOURCE_BAD_RESPONSE")
    items: list[dict[str, str]] = []
    for node in [] if items_node is None else list(items_node):
        if node.tag != "item" or any(len(child) for child in node):
            raise CollectError("SOURCE_BAD_RESPONSE")
        fields = [(child.tag, (child.text or "").strip()) for child in node]
        if len({tag for tag, _ in fields}) != len(fields):
            raise CollectError("SOURCE_BAD_RESPONSE")  # 같은 항목이 두 번이면 어느 값이 맞는지 알 수 없다.
        items.append(dict(fields))
    return Page(total, size or 0, page_no or 0, items)


def page_digest(items: list[dict[str, str]]) -> str:
    return hashlib.sha256(repr([sorted(i.items()) for i in items]).encode()).hexdigest()


class RtmsClient:
    def __init__(
        self, service_key: SecretStr, *, base_url: str = BASE_URL, rows_per_page: int = 1000, timeout_s: float = 15,
        retries: int = 2, backoff_s: float = 1.0, max_pages: int = 200, min_interval_s: float = 0.05,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._key = _plain_key(service_key)  # Encoding 키면 한 번 풀어 원래 값으로, Decoding 키는 그대로
        if "%" in self._key:
            # 한 번 풀어도 %가 남으면 이중 인코딩된 키다. 그대로 보내면 %25…로 한 번 더 인코딩돼 30(인코딩 오류)이 된다.
            raise CollectError("AUTH_KEY_INVALID")
        host = urllib.parse.urlsplit(base_url)
        if host.scheme != "https" and host.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("인증키가 들어가는 요청은 HTTPS만 허용합니다(로컬 테스트 서버 제외).")
        self._base_url = base_url
        self._rows = rows_per_page
        self._timeout_s = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._max_pages = max_pages
        self._min_interval_s = min_interval_s
        self._sleep = sleep
        self._opener = urllib.request.build_opener(_NoRedirect)
        self.calls = 0  # 실제로 보낸 요청 수(재시도 포함). 쿼터 보고용.

    def __repr__(self) -> str:
        return "RtmsClient()"

    def partition(self, lawd_cd: str, deal_ymd: str) -> Partition:
        """한 (구·군, 연월)의 모든 페이지. 전체 건수·페이지 크기·행 수가 모든 페이지에서 맞아야 끝난다."""
        if not _LAWD.fullmatch(lawd_cd) or not _YMD.fullmatch(deal_ymd):
            raise ValueError("잘못된 지역 코드 또는 계약 연월")
        items: list[dict[str, str]] = []
        total = size = 0
        previous = None
        for page_no in range(1, self._max_pages + 1):
            page = parse_page(self._get_with_retry(lawd_cd, deal_ymd, page_no))
            if page.total == 0 and not page.items:
                if page_no != 1:
                    raise CollectError("SOURCE_CHANGED")  # 앞 페이지에는 거래가 있었는데 사라졌다(03 포함).
                return Partition(lawd_cd, deal_ymd, 0, [], 1, page.result_code)
            if page.page_no not in (0, page_no):
                raise CollectError("SOURCE_BAD_RESPONSE")  # 다른 페이지를 받았다.
            if page_no == 1:
                total = page.total
                # 서버가 페이지 크기를 줄일 수는 있지만 늘릴 수는 없다. 응답에 없으면 요청 값으로 본다.
                size = page.size or self._rows
                if not 1 <= size <= self._rows:
                    raise CollectError("SOURCE_BAD_RESPONSE")
            elif page.total != total or (page.size and page.size != size):
                raise CollectError("SOURCE_CHANGED")
            expected = min(size, total - (page_no - 1) * size)
            if len(page.items) != expected:
                raise CollectError("SOURCE_PARTIAL", {"expected": expected, "received": len(page.items), "page": page_no})
            digest = page_digest(page.items)
            if digest == previous:
                raise CollectError("SOURCE_PARTIAL", {"repeated_page": page_no})
            previous = digest
            items.extend(page.items)
            if page_no * size >= total:
                return Partition(lawd_cd, deal_ymd, total, items, page_no)
        raise CollectError("SOURCE_TOO_LARGE")

    def _get_with_retry(self, lawd_cd: str, deal_ymd: str, page_no: int) -> bytes:
        for attempt in range(self._retries + 1):
            try:
                raw = self._get(lawd_cd, deal_ymd, page_no)
                parse_page(raw)  # 재시도할 게이트웨이 오류인지 여기서 확인한다(결과는 호출한 쪽이 다시 파싱).
                return raw
            except _Retryable as exc:
                logger.warning("collect_retry dataset=rent lawd=%s ymd=%s page=%d attempt=%d reason=%s",
                               lawd_cd, deal_ymd, page_no, attempt + 1, exc.code)
                if attempt == self._retries:
                    raise CollectError(exc.code, exc.stats) from None
                self._sleep(self._backoff_s * 2**attempt)
        raise AssertionError("unreachable")

    def _get(self, lawd_cd: str, deal_ymd: str, page_no: int) -> bytes:
        query = urllib.parse.urlencode(
            {"serviceKey": self._key, "LAWD_CD": lawd_cd, "DEAL_YMD": deal_ymd, "pageNo": page_no, "numOfRows": self._rows}
        )
        request = urllib.request.Request(f"{self._base_url}?{query}", headers={"Accept": "application/xml", "User-Agent": USER_AGENT})
        if self.calls and self._min_interval_s:
            self._sleep(self._min_interval_s)  # 초당 호출 한도를 넘지 않게 간격을 둔다.
        self.calls += 1
        failure: CollectError
        try:
            with self._opener.open(request, timeout=self._timeout_s) as response:
                raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                failure = CollectError("SOURCE_BAD_RESPONSE")
            else:
                return raw
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                failure = CollectError("AUTH_FAILED")
            elif exc.code == 429:
                failure = _Retryable("SOURCE_QUOTA")
            elif exc.code >= 500:
                failure = _Retryable("SOURCE_UNAVAILABLE")
            else:
                failure = CollectError("SOURCE_BAD_RESPONSE")
        except TimeoutError:
            failure = _Retryable("SOURCE_TIMEOUT")
        except urllib.error.URLError as exc:
            failure = _Retryable("SOURCE_TIMEOUT" if isinstance(exc.reason, TimeoutError) else "SOURCE_UNAVAILABLE")
        except (http.client.HTTPException, OSError):
            failure = _Retryable("SOURCE_UNAVAILABLE")
        # except 블록 밖에서 던져 원래 예외(요청 URL이 들어 있을 수 있음)를 연결하지 않는다.
        raise failure
