"""사진 질문 POST /api/chat/image (FR-012~014, AI-REQ-02~04, NFR-002·003·006).

multipart: image(필수, JPG·PNG 1장, 10MB 이하), query(선택, 500자 이하), district(선택, 부산 16개 구·군 이름).
- 본문은 메모리에서만 다룬다(프레임워크 폼 파서·임시 파일 없음). 받은 본문·사진 사본은 성공·실패·시간 초과·취소 모두 응답 전에 0으로 덮어쓴다.
- 입력 검증은 분석 가능 여부와 상관없이 먼저 한다(거부 사유 표시, FR-012). 분석은 app/vision.py의 전송 차단 조건을 모두 통과해야만 한다.
- 사진·파일 이름·질문·인식 원문·분석 결과를 저장하거나 로그에 남기지 않는다. 세션 데이터에도 넣지 않는다.
- 클라이언트가 연결을 끊으면(요청 취소) 남은 분석 단계를 취소한다.
"""
import asyncio
import logging
import time

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from app.ai import AIError
from app.cancel import Busy, Cancelled
from app.chat import clean_text
from app.errors import ApiError
from app.image_input import STATUS, FormInput, ImageRejected, ValidatedImage, parse_form, validate_image, wipe
from app.middleware import MULTIPART_BODY_LIMIT
from app.schemas import DISTRICTS

router = APIRouter(tags=["image"])
logger = logging.getLogger("movehome.image")
MAX_QUERY = 500
_POLL_S = 0.25


def _fields(form: FormInput) -> tuple[str | None, str | None]:
    query = form.query
    if query is not None:
        if len(query) > MAX_QUERY:
            raise ImageRejected("INVALID_INPUT")
        query = clean_text(query) or None
    district = form.district
    if district is not None:
        district = district.strip() or None
        if district is not None and district not in DISTRICTS:
            raise ImageRejected("INVALID_INPUT")
    return query, district


def _ai_error(exc: AIError) -> ApiError:
    if exc.kind == "blocked":
        return ApiError(503, "IMAGE_ANALYSIS_UNAVAILABLE", retryable=False)
    if exc.kind == "timeout":
        return ApiError(504, "TIMEOUT", retryable=True)
    if exc.kind == "cancelled":
        return ApiError(409, "CANCELLED")
    return ApiError(503, "AI_UNAVAILABLE", retryable=exc.kind not in ("auth",))


@router.post("/api/chat/image", summary="사진 질문 FR-012~014")
async def chat_image(request: Request) -> dict:
    analyzer = request.app.state.image
    scope = analyzer.new_scope()
    started = time.monotonic()
    buffer = bytearray()
    form: FormInput | None = None
    image: ValidatedImage | None = None
    outcome = "error"
    try:
        async for chunk in request.stream():
            buffer.extend(chunk)
            if len(buffer) > MULTIPART_BODY_LIMIT:
                raise ApiError(413, "PAYLOAD_TOO_LARGE")
        form = parse_form(buffer, request.headers.get("content-type"))
        wipe(buffer)
        query, district = _fields(form)
        image = await run_in_threadpool(validate_image, form.image)
        form.wipe()  # 원본은 더 쓰지 않는다(메타데이터를 뺀 사본만 남김)
        analyzed = image
        try:
            future = analyzer.pool.submit(lambda: analyzer.analyze(analyzed, query, district, scope))
        except Busy:
            raise ApiError(503, "AI_UNAVAILABLE", retryable=True) from None
        waiting = asyncio.wrap_future(future)
        while True:
            remaining = scope.remaining()
            if remaining <= 0:
                scope.cancel("timeout", wait=False)
                outcome = "timeout"
                raise ApiError(504, "TIMEOUT", retryable=True)
            done, _ = await asyncio.wait({waiting}, timeout=min(_POLL_S, remaining))
            if done:
                break
            if await request.is_disconnected():
                scope.cancel("cancelled", wait=False)
                outcome = "cancelled"
                raise ApiError(409, "CANCELLED")
        try:
            body = waiting.result()
        except AIError as exc:
            outcome = exc.kind
            raise _ai_error(exc) from None
        except Cancelled as exc:
            outcome = exc.reason
            raise _ai_error(AIError("cancelled" if exc.reason == "cancelled" else "timeout")) from None
        outcome = "ok"
        return body
    except ImageRejected as exc:
        outcome = "rejected"
        raise ApiError(STATUS.get(exc.code, 400), exc.code) from None
    finally:
        wipe(buffer)
        if form is not None:
            form.wipe()
        if image is not None:
            image.wipe()
        logger.info("image_request outcome=%s ms=%.0f", outcome, (time.monotonic() - started) * 1000)
