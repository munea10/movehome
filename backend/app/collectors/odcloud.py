"""공공데이터포털 odcloud Open API 클라이언트(페이지네이션·시간 제한·제한된 재시도·응답 검증).

공식 명세(https://infuser.odcloud.kr/api/stages/44436/api-docs, 2026-11-25 확인)
- 요청: page, perPage, returnType(기본 JSON), 인증키는 쿼리 serviceKey
- 응답: {page, perPage, totalCount, currentCount, matchCount, data[]}

인증키가 쿼리 문자열에 들어가므로 URL·예외 메시지·응답 원문을 로그나 오류에 남기지 않는다. 리다이렉트를 따라가지 않는다.
"""
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator

from pydantic import SecretStr

from . import CollectError

logger = logging.getLogger("movehome.collector")

BASE_URL = "https://api.odcloud.kr/api"
MAX_BODY = 30 * 1024 * 1024


class _Retryable(CollectError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 인증키가 다른 주소로 전달되지 않게 한다.


def _plain_key(key: SecretStr) -> str:
    """포털의 Encoding/Decoding 인증키 중 어느 쪽을 넣어도 같은 요청이 되게 한다."""
    value = key.get_secret_value().strip()
    if "%" in value:
        value = urllib.parse.unquote(value)
    if not value or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value):
        raise CollectError("AUTH_KEY_INVALID")
    return value


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class OdcloudClient:
    def __init__(
        self, service_key: SecretStr, *, base_url: str = BASE_URL, per_page: int = 100, timeout_s: float = 15,
        retries: int = 2, backoff_s: float = 1.0, max_pages: int = 1000, sleep: Callable[[float], None] = time.sleep,
    ):
        self._key = _plain_key(service_key)
        self._base_url = base_url
        self._per_page = per_page
        self._timeout_s = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._max_pages = max_pages
        self._sleep = sleep
        self._opener = urllib.request.build_opener(_NoRedirect)

    def __repr__(self) -> str:
        return "OdcloudClient()"

    def rows(self, path: str) -> Iterator[dict]:
        """모든 페이지의 행. 첫 페이지의 전체 건수·페이지 크기와 모든 페이지가 정확히 맞아야 끝난다.

        도중에 전체 건수가 바뀌면 행이 밀려 빠질 수 있으므로 완전한 결과로 보지 않는다(실패 → 기존 데이터 유지, 나중에 다시 실행).
        """
        total = size = 0
        for page in range(1, self._max_pages + 1):
            page_total, page_size, data = self._page(path, page)
            if page == 1:
                total, size = page_total, page_size
            elif (page_total, page_size) != (total, size):
                raise CollectError("SOURCE_CHANGED")
            if len(data) != min(size, total - (page - 1) * size):
                raise CollectError("SOURCE_PARTIAL")
            yield from data
            if page * size >= total:
                return
        raise CollectError("SOURCE_TOO_LARGE")

    def _page(self, path: str, page: int) -> tuple[int, int, list[dict]]:
        body = self._json(path, page)
        total, data = body.get("totalCount"), body.get("data")
        if not _is_count(total) or not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise CollectError("SOURCE_BAD_RESPONSE")
        # 명세에 있는 값이 요청·내용과 다르면 다른 페이지를 받았거나 잘린 응답이다.
        if body.get("page", page) != page or body.get("currentCount", len(data)) != len(data):
            raise CollectError("SOURCE_BAD_RESPONSE")
        # 서버가 페이지 크기를 줄일 수는 있지만 늘리거나 0이 될 수는 없다.
        size = body.get("perPage", self._per_page)
        if not _is_count(size) or not 1 <= size <= self._per_page:
            raise CollectError("SOURCE_BAD_RESPONSE")
        return total, size, data

    def _json(self, path: str, page: int) -> dict:
        raw = self._get_with_retry(path, page)
        try:
            body = json.loads(raw)
        except ValueError:
            # 게이트웨이 오류는 HTTP 200과 XML로 올 수 있다(공공데이터포털 오픈API 에러코드 안내). 코드 이름만 확인한다.
            if b"LIMITED_NUMBER_OF_SERVICE_REQUESTS" in raw:
                raise CollectError("SOURCE_QUOTA") from None
            if b"SERVICE_KEY" in raw or b"SERVICE KEY" in raw:
                raise CollectError("AUTH_FAILED") from None
            raise CollectError("SOURCE_BAD_RESPONSE") from None
        if not isinstance(body, dict):
            raise CollectError("SOURCE_BAD_RESPONSE")
        if "data" not in body and "code" in body:
            raise CollectError("AUTH_FAILED" if body["code"] == -401 else "SOURCE_ERROR")
        return body

    def _get_with_retry(self, path: str, page: int) -> bytes:
        for attempt in range(self._retries + 1):
            try:
                return self._get(path, page)
            except _Retryable as exc:
                logger.warning("collect_retry path=%s page=%d attempt=%d reason=%s", path, page, attempt + 1, exc.code)
                if attempt == self._retries:
                    raise CollectError(exc.code) from None
                self._sleep(self._backoff_s * 2**attempt)
        raise AssertionError("unreachable")

    def _get(self, path: str, page: int) -> bytes:
        query = urllib.parse.urlencode({"page": page, "perPage": self._per_page, "returnType": "JSON", "serviceKey": self._key})
        request = urllib.request.Request(f"{self._base_url}{path}?{query}", headers={"Accept": "application/json"})
        failure: CollectError
        try:
            with self._opener.open(request, timeout=self._timeout_s) as response:
                raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                failure = CollectError("SOURCE_BAD_RESPONSE")
            elif raw.lstrip().startswith(b"<") and b"PER_SECOND_EXCEEDS" in raw:
                failure = _Retryable("SOURCE_QUOTA")  # 초당 호출 한도: 잠시 뒤 다시 시도한다.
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
