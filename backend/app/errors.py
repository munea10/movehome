"""공통 오류 응답 {code, message, retryable} (API_CONTRACT 공통 규칙).

- message는 코드별 고정 문구만 쓴다. 요청 값(질의·주소·생활 조건 등)을 되돌려주지 않는다.
- FastAPI 기본 422 응답은 입력 값을 그대로 포함하므로 400 INVALID_INPUT으로 바꾼다.
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("movehome.error")

MESSAGES: dict[str, str] = {
    "INVALID_INPUT": "입력한 내용을 확인해 주세요.",
    "NOT_FOUND": "요청한 정보를 찾을 수 없어요.",
    "METHOD_NOT_ALLOWED": "지원하지 않는 요청 방식이에요.",
    "PAYLOAD_TOO_LARGE": "요청 크기가 너무 커요.",
    "UNSUPPORTED_MEDIA_TYPE": "지원하지 않는 요청 형식이에요.",
    "SESSION_EXPIRED": "일정 시간 사용하지 않아 입력한 조건과 대화가 삭제됐어요. 다시 입력해 주세요.",
    "UNAUTHORIZED": "인증이 필요해요.",
    "FORBIDDEN": "이 작업을 할 수 있는 권한이 없어요.",
    "CONFLICT": "이미 진행 중인 작업이 있어요.",
    "NOT_IMPLEMENTED": "아직 실제 서버에 연결되지 않은 기능이에요.",
    "SERVICE_UNAVAILABLE": "서비스를 일시적으로 사용할 수 없어요. 잠시 후 다시 시도해 주세요.",
    "INTERNAL_ERROR": "서버에서 요청을 처리하지 못했어요.",
}

RETRYABLE = {"SERVICE_UNAVAILABLE"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, *, retryable: bool | None = None, headers: dict[str, str] | None = None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.retryable = code in RETRYABLE if retryable is None else retryable
        self.headers = headers


def error_body(code: str, retryable: bool | None = None) -> dict:
    return {
        "code": code,
        "message": MESSAGES.get(code, MESSAGES["INTERNAL_ERROR"]),
        "retryable": code in RETRYABLE if retryable is None else retryable,
    }


def error_response(status: int, code: str, retryable: bool | None = None, headers: dict[str, str] | None = None) -> JSONResponse:
    response = JSONResponse(error_body(code, retryable), status_code=status, headers=headers)
    # 로깅 미들웨어가 값 없이 코드만 기록할 수 있게 남긴다.
    response.headers["X-Error-Code"] = code
    return response


_HTTP_CODES = {400: "INVALID_INPUT", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE", 415: "UNSUPPORTED_MEDIA_TYPE"}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.retryable, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        # 어떤 필드가 틀렸는지(위치)만 디버그 로그에 남기고 값은 남기지 않는다.
        logger.debug("validation_failed fields=%s", [".".join(map(str, e.get("loc", ()))) for e in exc.errors()])
        return error_response(400, "INVALID_INPUT")

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = _HTTP_CODES.get(exc.status_code, "INTERNAL_ERROR" if exc.status_code >= 500 else "INVALID_INPUT")
        return error_response(exc.status_code, code)

    # 처리하지 못한 예외는 middleware.RequestMiddleware가 500 INTERNAL_ERROR로 바꾸고 예외 종류만 기록한다.
