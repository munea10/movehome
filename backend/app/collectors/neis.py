"""NEIS 교육정보 개방 포털 Open API 클라이언트(학교기본정보 schoolInfo, DATA-05).

공식 확인(2026-11-28, open.neis.go.kr 데이터셋 페이지·활용가이드)
- 요청: GET https://open.neis.go.kr/hub/schoolInfo, 기본인자 KEY·Type(json)·pIndex·pSize(기본 100), 시도교육청코드 ATPT_OFCDC_SC_CODE.
- 인증키가 없으면 샘플 5건만 나온다. 실제 수집은 인증키가 있어야 한다(키 없이 부르지 않는다).
- 응답: {"schoolInfo": [{"head": [{"list_total_count": n}, {"RESULT": {"CODE": "INFO-000", ...}}]}, {"row": [...]}]}
- 확인하지 못한 것: 오류 코드표·오류 응답 형식(공식 페이지의 메시지 설명이 비어 있음), pSize 최대값, 일일 호출 한도.
  그래서 정상 코드 INFO-000만 성공으로 보고, 그 밖의 코드는 모두 실패로 처리한다(아래 코드별 구분은 미확인 추정이며 실패라는 결과는 같다).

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

BASE_URL = "https://open.neis.go.kr/hub"
MAX_BODY = 10 * 1024 * 1024
SUCCESS = "INFO-000"
NO_DATA = "INFO-200"  # 미확인(관례상 '해당하는 데이터 없음'). 정상 결과로 보지 않고 SOURCE_EMPTY로 실패시킨다.


class _Retryable(CollectError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 인증키가 다른 주소로 전달되지 않게 한다.


def _plain_key(key: SecretStr) -> str:
    value = key.get_secret_value().strip()
    if not value or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value) or len(value) > 200:
        raise CollectError("AUTH_KEY_INVALID")
    return value


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _result_failure(code: str) -> CollectError:
    """INFO-000이 아닌 결과 코드. 공식 코드표를 확인하지 못해 접두·번호로만 크게 나눈다(모두 실패, 기존 데이터 유지)."""
    if code == NO_DATA:
        return CollectError("SOURCE_EMPTY")
    if code in ("INFO-300", "ERROR-290"):
        return CollectError("AUTH_FAILED")
    if code == "ERROR-337":
        return CollectError("SOURCE_QUOTA")
    if code.startswith("ERROR-5") or code.startswith("ERROR-6"):
        return _Retryable("SOURCE_UNAVAILABLE")
    return CollectError("SOURCE_ERROR")


class NeisClient:
    def __init__(
        self, api_key: SecretStr, *, base_url: str = BASE_URL, page_size: int = 100, timeout_s: float = 15,
        retries: int = 1, backoff_s: float = 1.0, max_pages: int = 200, sleep: Callable[[float], None] = time.sleep,
    ):
        self._key = _plain_key(api_key)
        self._base_url = base_url
        self._page_size = page_size
        self._timeout_s = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._max_pages = max_pages
        self._sleep = sleep
        self._opener = urllib.request.build_opener(_NoRedirect)

    def __repr__(self) -> str:
        return "NeisClient()"

    def rows(self, service: str, filters: dict[str, str]) -> Iterator[dict]:
        """모든 페이지의 행. 첫 페이지의 전체 건수와 모든 페이지가 정확히 맞아야 끝난다.

        도중에 전체 건수가 바뀌면 행이 밀려 빠질 수 있으므로 완전한 결과로 보지 않는다(실패 → 기존 데이터 유지).
        """
        total = 0
        size = self._page_size
        for page in range(1, self._max_pages + 1):
            page_total, data = self._page(service, filters, page)
            if page == 1:
                total = page_total
                if total == 0:
                    raise CollectError("SOURCE_EMPTY")
            elif page_total != total:
                raise CollectError("SOURCE_CHANGED")
            if len(data) != min(size, total - (page - 1) * size):
                raise CollectError("SOURCE_PARTIAL", {"page": page, "rows": len(data)})
            yield from data
            if page * size >= total:
                return
        raise CollectError("SOURCE_TOO_LARGE")

    def _page(self, service: str, filters: dict[str, str], page: int) -> tuple[int, list[dict]]:
        body = self._json(service, filters, page)
        # 결과가 없거나 오류면 서비스 이름 대신 최상위 RESULT만 오는 형식으로 알려져 있다(미확인). 어느 쪽이든 INFO-000이 아니면 실패다.
        if service not in body:
            result = body.get("RESULT")
            code = result.get("CODE") if isinstance(result, dict) else None
            if isinstance(code, str) and code != SUCCESS:
                raise _result_failure(code)
            raise CollectError("SOURCE_BAD_RESPONSE")
        parts = body[service]
        if not isinstance(parts, list) or len(parts) != 2 or not all(isinstance(p, dict) for p in parts):
            raise CollectError("SOURCE_BAD_RESPONSE")
        head, rows = parts[0].get("head"), parts[1].get("row")
        if not isinstance(head, list) or not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise CollectError("SOURCE_BAD_RESPONSE")
        total = code = None
        for item in head:
            if isinstance(item, dict) and "list_total_count" in item:
                total = item["list_total_count"]
            if isinstance(item, dict) and isinstance(item.get("RESULT"), dict):
                code = item["RESULT"].get("CODE")
        if code != SUCCESS:
            raise _result_failure(code) if isinstance(code, str) else CollectError("SOURCE_BAD_RESPONSE")
        if not _is_count(total):
            raise CollectError("SOURCE_BAD_RESPONSE")
        return total, rows

    def _json(self, service: str, filters: dict[str, str], page: int) -> dict:
        for attempt in range(self._retries + 1):
            try:
                raw = self._get(service, filters, page)
                try:
                    body = json.loads(raw)
                except ValueError:
                    raise CollectError("SOURCE_BAD_RESPONSE") from None  # 오류가 XML·HTML로 오는 경우 포함
                if not isinstance(body, dict):
                    raise CollectError("SOURCE_BAD_RESPONSE")
                if service not in body and isinstance(body.get("RESULT"), dict):
                    code = body["RESULT"].get("CODE")
                    if isinstance(code, str) and isinstance(_result_failure(code), _Retryable):
                        raise _result_failure(code)
                return body
            except _Retryable as exc:
                logger.warning("collect_retry service=%s page=%d attempt=%d reason=%s", service, page, attempt + 1, exc.code)
                if attempt == self._retries:
                    raise CollectError(exc.code) from None
                self._sleep(self._backoff_s * 2**attempt)
        raise AssertionError("unreachable")

    def _get(self, service: str, filters: dict[str, str], page: int) -> bytes:
        query = urllib.parse.urlencode(
            {"KEY": self._key, "Type": "json", "pIndex": page, "pSize": self._page_size, **filters}
        )
        # Accept 머리글을 보내지 않는다: 실제 서버는 'Accept: application/json'이면 HTTP 500을 돌려준다(2026-11-28 실제 확인,
        # 같은 요청에서 머리글만 빼면 200·application/json). 형식은 Type=json으로 정한다.
        request = urllib.request.Request(f"{self._base_url}/{service}?{query}")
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
            logger.warning("neis_http_status service=%s page=%d status=%d", service, page, exc.code)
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
        except (http.client.HTTPException, OSError) as exc:
            # 원인 구분용으로 예외 종류 이름만 남긴다(메시지에는 URL·인증키가 들어 있을 수 있다).
            logger.warning("neis_transport_error service=%s page=%d type=%s", service, page, type(exc).__name__)
            failure = _Retryable("SOURCE_UNAVAILABLE")
        # except 블록 밖에서 던져 원래 예외(요청 URL·인증키가 들어 있을 수 있음)를 연결하지 않는다.
        raise failure
