"""공통 오류 응답 {code, message, retryable} (API_CONTRACT 공통 규칙).

- message는 코드별 고정 문구만 쓴다. 요청 값(질의·주소·생활 조건 등)을 되돌려주지 않는다.
- FastAPI 기본 422 응답은 입력 값을 그대로 포함하므로 400 INVALID_INPUT으로 바꾼다.
"""
import logging

import psycopg

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .db import DatabaseUnavailable
from .schemas import SCHEMA_FIELDS

logger = logging.getLogger("movehome.error")

MESSAGES: dict[str, str] = {
    "INVALID_INPUT": "입력한 내용을 확인해 주세요.",
    "NOT_FOUND": "요청한 정보를 찾을 수 없어요.",
    "METHOD_NOT_ALLOWED": "지원하지 않는 요청 방식이에요.",
    "PAYLOAD_TOO_LARGE": "요청 크기가 너무 커요.",
    "UNSUPPORTED_MEDIA_TYPE": "지원하지 않는 요청 형식이에요.",
    "SESSION_EXPIRED": "세션이 종료되었거나 만료되었습니다. 다시 이용해 주세요.",
    "UNAUTHORIZED": "인증이 필요해요.",
    "FORBIDDEN": "이 작업을 할 수 있는 권한이 없어요.",
    "CONFLICT": "이미 진행 중인 작업이 있어요.",
    "CANCELLED": "새 대화를 시작해 이전 요청을 취소했어요.",
    "NOT_IMPLEMENTED": "아직 실제 서버에 연결되지 않은 기능이에요.",
    "AI_UNAVAILABLE": "AI 답변을 지금은 만들 수 없어요(일시 장애 또는 무료 이용 한도). 다른 기능은 계속 이용할 수 있어요.",
    "TIMEOUT": "응답이 늦어지고 있어요. 잠시 후 다시 시도해 주세요.",
    "SERVICE_UNAVAILABLE": "서비스를 일시적으로 사용할 수 없어요. 잠시 후 다시 시도해 주세요.",
    # 지도·주변 시설(DATA-06) 조회 실패. 목록 등 다른 정보는 그대로 보여 준다(API_CONTRACT 공통 오류 예시 코드).
    "MAP_UNAVAILABLE": "지도·주변 시설 정보를 지금 불러올 수 없어요. 다른 정보는 그대로 볼 수 있어요.",
    # 결과 없음과 구분: 필요한 공식 자료를 아직 확보·수집하지 않았다(재시도해도 같다).
    "DATA_UNAVAILABLE": "이 기능에 필요한 자료가 아직 준비되지 않았어요.",
    # 검증된 자료(역·학교·행정동 이름)에서 위치를 찾지 못했고 주소 변환도 지금 쓸 수 없다. 임의 좌표를 쓰지 않는다.
    "GEOCODER_UNAVAILABLE": "지금은 주소를 위치로 바꿀 수 없어요. 도시철도역 이름이나 학교 이름으로 찾아 주세요.",
    "INTERNAL_ERROR": "서버에서 요청을 처리하지 못했어요.",
    # 사진 질문(FR-012). 사유만 알리고 파일 이름·내용은 되돌려주지 않는다.
    "TOO_MANY_REQUESTS": "요청이 너무 많아요. 잠시 후 다시 시도해 주세요.",
    "JOB_UNAVAILABLE": "이 데이터는 지금 서버에서 갱신할 수 없어요. 데이터 상태의 사유를 확인해 주세요.",
    "ALREADY_SUBMITTED": "이 답변에 대한 의견은 이미 받았어요.",
    "SCHEMA_OUTDATED": "서버 DB 구조가 최신이 아니라 이 기능을 쓸 수 없어요. 관리자는 마이그레이션 적용 상태를 확인해 주세요.",
    "IMAGE_REQUIRED": "사진 1장을 함께 올려 주세요.",
    "IMAGE_COUNT": "사진은 한 번에 1장만 올릴 수 있어요(움직이는 사진 제외).",
    "IMAGE_TYPE": "JPG 또는 PNG 사진만 올릴 수 있어요. 파일 확장자나 형식을 바꾼 파일은 받을 수 없어요.",
    "IMAGE_TOO_LARGE": "사진은 10MB 이하만 올릴 수 있어요.",
    "IMAGE_CORRUPT": "사진을 열 수 없어요. 파일이 손상됐을 수 있으니 다른 사진을 올려 주세요.",
    "IMAGE_DIMENSIONS": "사진 해상도가 너무 커요. 한 변 10,000픽셀, 전체 4,000만 픽셀 이하로 줄여 주세요.",
    "IMAGE_ANALYSIS_UNAVAILABLE": "개인정보 보호 조건이 확인되지 않아 지금은 사진 분석을 사용할 수 없어요. 다른 기능은 계속 이용할 수 있어요.",
}

RETRYABLE = {"SERVICE_UNAVAILABLE", "MAP_UNAVAILABLE"}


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


# 검증 오류 위치에는 사용자가 만든 JSON 키가 들어올 수 있으므로, 이 이름만 로그에 남긴다.
_LOC_NAMES = SCHEMA_FIELDS | {"body", "query", "path", "header", "cookie"}
_MAX_LOGGED_ERRORS = 10


def _safe_validation_errors(exc: RequestValidationError) -> list[str]:
    """'오류 분류:위치' 목록. 분류는 pydantic의 고정 코드이고, 위치는 스키마 필드 이름과 목록 순번만 쓴다(입력 값·임의 키 제외)."""
    found: dict[str, None] = {}
    for error in exc.errors():
        kind = str(error.get("type", ""))
        loc = list(error.get("loc", ()))
        names = [str(p) if isinstance(p, int) or p in _LOC_NAMES else "?" for p in loc]
        if kind == "extra_forbidden" and names:
            names[-1] = "?"  # 스키마에 없는 키는 항상 사용자 입력이다.
        found[f"{kind}:{'.'.join(names)}"] = None
        if len(found) >= _MAX_LOGGED_ERRORS:
            break
    return list(found)


_HTTP_CODES = {400: "INVALID_INPUT", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE", 415: "UNSUPPORTED_MEDIA_TYPE"}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.retryable, exc.headers)

    @app.exception_handler(DatabaseUnavailable)
    async def _database(_: Request, exc: DatabaseUnavailable):
        return error_response(503, "SERVICE_UNAVAILABLE")

    @app.exception_handler(psycopg.errors.UndefinedTable)
    @app.exception_handler(psycopg.errors.UndefinedColumn)
    async def _schema(_: Request, exc: Exception):
        # 마이그레이션이 적용되지 않은 DB. 표·열 이름이 든 원문은 응답·로그에 넣지 않는다.
        logger.error("db_schema_outdated type=%s", type(exc).__name__)
        return error_response(503, "SCHEMA_OUTDATED", retryable=False)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        # 오류 분류와 스키마 필드 이름만 디버그 로그에 남기고, 값과 사용자가 만든 키는 남기지 않는다.
        logger.debug("validation_failed errors=%s", _safe_validation_errors(exc))
        return error_response(400, "INVALID_INPUT")

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = _HTTP_CODES.get(exc.status_code, "INTERNAL_ERROR" if exc.status_code >= 500 else "INVALID_INPUT")
        return error_response(exc.status_code, code)

    # 처리하지 못한 예외는 middleware.RequestMiddleware가 500 INTERNAL_ERROR로 바꾸고 예외 종류만 기록한다.
