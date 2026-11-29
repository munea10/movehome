"""사진 질문 POST /api/chat/image (FR-012~014, AI-REQ-02~04, NFR-002·003·006).

multipart: image(필수, JPG·PNG 1장, 10MB 이하), query(선택, 500자 이하), district(선택, 부산 16개 구·군 이름).
- 본문은 메모리에서만 다룬다(프레임워크 폼 파서·임시 파일 없음). 받은 본문·사진 사본은 성공·실패·시간 초과·취소 모두 응답 전에 0으로 덮어쓴다.
- 입력 검증은 분석 가능 여부와 상관없이 먼저 한다(거부 사유 표시, FR-012). 분석은 app/vision.py의 전송 차단 조건을 모두 통과해야만 한다.
- 사진·파일 이름·질문·인식 원문·분석 결과를 저장하거나 로그에 남기지 않는다. 세션 데이터에도 넣지 않는다.
- 클라이언트가 연결을 끊으면(요청 취소) 남은 분석 단계를 취소한다.
- 세션 수명(이미지 세션 취소): 분석 요청은 지금 세션의 대화(X-MoveHome-Conversation, 상담과 같은 대화 식별자)에 등록된다.
  세션 종료·만료·정리·'새 대화' 때 즉시 취소되고(남은 단계·재시도·외부 전송 없음), 끝난 뒤 세션·대화가 그대로일 때만 결과를 돌려준다
  (늦게 끝난 결과는 새 대화·새 세션에 보이지 않는다). 탭이 묶인 세션(X-MoveHome-Session)이 이미 끝났으면 분석하지 않고 401.
  세대 증명·활성 세션으로 대화를 확인하고, 대화 식별자를 받지 못하면 본문을 읽지 않는다.
"""
import re
import asyncio
import logging
import time

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from app.ai import AIError
from app.cancel import Busy, Cancelled
from app.chat import clean_text
from app.errors import ApiError
from app.image_input import STATUS, FormInput, ImageRejected, ValidatedImage, parse_form, validate_image, wipe
from app.middleware import MULTIPART_BODY_LIMIT
from app.schemas import DISTRICTS
from app.session_generation import request_generation

from .chat import _closed
from .session import expected_session, identify, session_tokens

router = APIRouter(tags=["image"])
logger = logging.getLogger("movehome.image")
MAX_QUERY = 500
_POLL_S = 0.25
CONVERSATION_HEADER = "X-MoveHome-Conversation"
_CONVERSATION = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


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


def _late(store, tokens, ticket, error: ApiError) -> ApiError:
    """세션이 끝나서 취소된 경우 401(끝난 세션 식별자), 대화만 초기화됐으면 409. 그 밖은 원래 오류."""
    if ticket is None or ticket.data is None:
        return error
    alive = store.resolve(tokens, touch=False, expected=ticket.data.public_id).data is ticket.data
    if not alive:
        return _closed([ticket.data.public_id])
    if not store.chat_alive(tokens, ticket):
        return ApiError(409, "CANCELLED")
    return error


async def _read_upload(request: Request, buffer: bytearray, scope) -> None:
    async def receive() -> None:
        async for chunk in request.stream():
            scope.check()
            buffer.extend(chunk)
            if len(buffer) > MULTIPART_BODY_LIMIT:
                raise ApiError(413, "PAYLOAD_TOO_LARGE")

    loop = asyncio.get_running_loop()
    reading = asyncio.create_task(receive())
    undo = scope.on_cancel(lambda: loop.call_soon_threadsafe(reading.cancel))
    try:
        await asyncio.wait_for(reading, timeout=max(0.0, scope.remaining()))
    except TimeoutError:
        scope.cancel("timeout", wait=False)
        scope.check()
    except asyncio.CancelledError:
        if scope.reason is None:
            scope.cancel("cancelled", wait=False)
            raise
        scope.check()
    finally:
        undo()


@router.post("/api/chat/image", summary="사진 질문 FR-012~014")
async def chat_image(request: Request, response: Response) -> dict:
    analyzer = request.app.state.image
    store = request.app.state.sessions
    scope = analyzer.new_scope()
    started = time.monotonic()
    buffer = bytearray()
    form: FormInput | None = None
    image: ValidatedImage | None = None
    ticket = None
    tokens = session_tokens(request)
    conversation = request.headers.get(CONVERSATION_HEADER)
    if conversation is None or not _CONVERSATION.fullmatch(conversation):
        raise ApiError(400, "INVALID_INPUT")
    outcome = "error"
    try:
        ticket = store.begin_chat(tokens, conversation, [], expected=expected_session(request), scope=scope,
                                  generation=request_generation(request))
        if ticket.closed or ticket.data is None:
            outcome = "session_closed"
            raise _closed(ticket.closed)
        if ticket.reset:
            outcome = "cancelled"
            raise ApiError(409, "CANCELLED")
        await _read_upload(request, buffer, scope)
        form = parse_form(buffer, request.headers.get("content-type"))
        wipe(buffer)
        query, district = _fields(form)
        image = await run_in_threadpool(validate_image, form.image)
        form.wipe()  # 원본은 더 쓰지 않는다(메타데이터를 뺀 사본만 남김)
        scope.check()
        analyzed = image
        try:
            future = analyzer.pool.submit(lambda: analyzer.analyze(analyzed, query, district, scope))
        except Busy:
            raise ApiError(503, "AI_UNAVAILABLE", retryable=True) from None
        waiting = asyncio.wrap_future(future)
        # 응답을 먼저 반환해도 나중에 끝나는 작업의 예외가 로그로 흘러가지 않게 한다.
        waiting.add_done_callback(lambda result: None if result.cancelled() else result.exception())
        while True:
            remaining = scope.remaining()
            if remaining <= 0:
                scope.cancel("timeout", wait=False)
                outcome = "timeout"
                raise ApiError(504, "TIMEOUT", retryable=True)
            done, _ = await asyncio.wait({waiting}, timeout=min(_POLL_S, remaining))
            if done:
                break
            if scope.reason is not None:
                # 세션 종료·만료·새 대화로 취소됐다. 작업 스레드가 끝나기를 기다리지 않는다(끝날 때까지 작업 한도에 남는다).
                outcome = "cancelled"
                raise _late(store, tokens, ticket, ApiError(409, "CANCELLED"))
            if await request.is_disconnected():
                scope.cancel("cancelled", wait=False)
                outcome = "cancelled"
                raise ApiError(409, "CANCELLED")
        try:
            body = waiting.result()
        except AIError as exc:
            outcome = exc.kind
            raise _late(store, tokens, ticket, _ai_error(exc)) from None
        except Cancelled as exc:
            outcome = exc.reason
            raise _late(store, tokens, ticket, _ai_error(AIError("cancelled" if exc.reason == "cancelled" else "timeout"))) from None
        if ticket.data is not None and not store.chat_alive(tokens, ticket):
            # 분석하는 사이 세션이 끝났거나 '새 대화'로 초기화했다. 늦은 결과를 돌려주지 않는다.
            outcome = "late"
            raise _late(store, tokens, ticket, ApiError(409, "CANCELLED"))
        outcome = "ok"
        identify(response, ticket.data.public_id)
        return body
    except Cancelled as exc:
        outcome = exc.reason
        raise _late(store, tokens, ticket, _ai_error(AIError("cancelled" if exc.reason == "cancelled" else "timeout"))) from None
    except ImageRejected as exc:
        outcome = "rejected"
        raise ApiError(STATUS.get(exc.code, 400), exc.code) from None
    finally:
        if ticket is not None:
            store.end_chat(ticket, scope)
        wipe(buffer)
        if form is not None:
            form.wipe()
        if image is not None:
            image.wipe()
        logger.info("image_request outcome=%s ms=%.0f", outcome, (time.monotonic() - started) * 1000)
