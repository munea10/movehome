"""요청 공통 처리(COMP-02, NFR-006): 안전한 로깅, 본문 크기 제한, 출처 확인(CSRF 보조), 예외 처리.

로그에는 방법·경로 템플릿·상태·처리 시간·오류 코드만 남긴다.
질의 원문, 주소, 생활 조건, 이미지, 쿼리 문자열, 쿠키·세션 토큰, 비밀번호, API Key는 기록하지 않는다.
"""
import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import error_response

logger = logging.getLogger("movehome.request")

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
JSON_BODY_LIMIT = 64 * 1024
# 이미지 질의(FR-012: 10MB 이하)용 여유분. 실제 파일 검증은 app/image_input.py가 한다.
MULTIPART_BODY_LIMIT = 11 * 1024 * 1024


class _BodyTooLarge(Exception):
    pass


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


class RequestMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: list[str]):
        self.app = app
        self.allowed_origins = set(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        method = scope["method"]
        status = 0
        error_code: str | None = None
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status, error_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                headers = list(message.get("headers", []))
                names = {key for key, _ in headers}
                for key, value in headers:
                    if key == b"x-error-code":
                        error_code = value.decode("latin-1")
                # 생활 조건 등 세션 응답이 브라우저·프록시 캐시에 남지 않게 한다.
                if b"cache-control" not in names:
                    headers.append((b"cache-control", b"no-store"))
                headers.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": headers}
            await send(message)

        async def reject(code_status: int, code: str) -> None:
            await error_response(code_status, code)(scope, receive, send_wrapper)

        try:
            if method in UNSAFE_METHODS and not self._origin_allowed(scope):
                await reject(403, "FORBIDDEN")
                return

            content_type = (_header(scope, b"content-type") or "").lower()
            limit = MULTIPART_BODY_LIMIT if content_type.startswith("multipart/form-data") else JSON_BODY_LIMIT
            length = _header(scope, b"content-length")
            if length is not None and (not length.isdigit() or int(length) > limit):
                await reject(413, "PAYLOAD_TOO_LARGE")
                return

            received = 0

            async def limited_receive() -> Message:
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > limit:
                        raise _BodyTooLarge
                return message

            await self.app(scope, limited_receive, send_wrapper)
        except _BodyTooLarge:
            if not response_started:
                await reject(413, "PAYLOAD_TOO_LARGE")
        except Exception as exc:  # noqa: BLE001 - 예외 메시지에 입력 값이 섞일 수 있어 종류만 기록한다.
            logger.error("unhandled_error type=%s", type(exc).__name__)
            if not response_started:
                await reject(500, "INTERNAL_ERROR")
        finally:
            route = scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            logger.info(
                "request method=%s route=%s status=%s duration_ms=%.1f code=%s",
                method, path, status, (time.perf_counter() - started) * 1000, error_code or "-",
            )

    def _origin_allowed(self, scope: Scope) -> bool:
        """쿠키를 쓰는 상태 변경 요청은 허용한 출처(또는 출처 헤더 없는 비브라우저 요청)만 받는다.

        SameSite=Lax 쿠키와 함께 다른 사이트에서의 위조 요청(CSRF)을 막는 보조 수단이다.
        """
        if _header(scope, b"sec-fetch-site") == "cross-site" and _header(scope, b"origin") not in self.allowed_origins:
            return False
        origin = _header(scope, b"origin")
        if origin is None:
            return True
        return origin.rstrip("/") in self.allowed_origins


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # uvicorn 접근 로그는 쿼리 문자열을 포함하므로 끈다(요청 로그는 위 미들웨어가 남긴다).
    logging.getLogger("uvicorn.access").disabled = True
    # ChromaDB HTTP 클라이언트의 요청별 로그는 줄인다.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
