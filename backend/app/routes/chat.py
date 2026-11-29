"""텍스트 상담 POST /api/chat(FR-001~005, AI-REQ-01~03·05)와 새 대화 POST /api/chat/conversation/reset.

본문 {query, history?, conversationId?}. 응답에 conversationId를 더한다(팀 최종 합의 전, B 승인 2026-11-26).
- 이전 대화(history)는 지금 살아 있는 세션의 같은 대화에서 서버가 실제로 답한 내용과 해시가 맞을 때만 쓴다.
  세션이 끝났거나 만료됐거나, 새 대화를 시작했거나, 이전 세션의 식별자이면 버리고 질문만으로 답한다.
- 요청 머리글 X-MoveHome-Session으로 기대한 세션이 이미 끝났으면 아무것도 하지 않고 401(끝난 세션 식별자를 알려 준다).
- 요청은 세션·대화에 등록되어(검사와 등록이 한 잠금 안), 세션 종료·만료·대화 초기화 때 즉시 취소된다.
  그 뒤에는 분류·생성 호출과 재시도를 새로 보내지 않고, 진행 중인 연결은 닫고, 늦은 결과는 버린다.
- 요청 전체 마감 30초: 작업은 한도가 있는 작업 스레드에서 하고, 응답은 마감에 맞춰 돌려준다(작업이 끝나지 않아도).
- 서버는 대화 원문을 저장하지 않는다(세션 메모리에 해시만, 대화마다 최근 5턴).
"""
from concurrent.futures import TimeoutError as FutureTimeout

from fastapi import APIRouter, Request, Response

from app.ai import AIError, HistoryTurn
from app.cancel import Busy, Cancelled
from app.chat import DEADLINE_S, api_error, clean_text
from app.errors import ApiError
from app.schemas import ChatRequest, ChatResetRequest
from app.session_generation import request_generation

from .session import CLOSED_HEADER, SESSION_HEADER, expected_session, identify, session_tokens

router = APIRouter(tags=["chat"])
_GRACE_S = 0.0  # 마감을 늘리지 않는다(작업은 마감 때 취소되고, 끝나지 않은 작업은 작업 스레드 한도에 남는다)


def _closed(ids) -> ApiError:
    return ApiError(401, "SESSION_EXPIRED", headers={SESSION_HEADER: "", CLOSED_HEADER: ",".join(ids)} if ids else {SESSION_HEADER: ""})


@router.post("/api/chat", summary="텍스트 상담 FR-001~005")
def chat(body: ChatRequest, request: Request, response: Response) -> dict:
    store = request.app.state.sessions
    service = request.app.state.chat
    scope = service.new_scope()  # 요청 시작부터 하나의 단조 시계 마감(30초)
    if not service.available:
        raise ApiError(503, "AI_UNAVAILABLE", retryable=False)
    tokens = session_tokens(request)
    expected = expected_session(request)
    query = clean_text(body.query)
    history = [(clean_text(t.query), None if t.answer is None else clean_text(t.answer)) for t in body.history]
    ticket = store.begin_chat(tokens, body.conversationId, history, expected=expected, scope=scope,
                              generation=request_generation(request))
    if ticket.closed:
        raise _closed(ticket.closed)
    if ticket.data is None:
        raise _closed(())
    if ticket.reset:
        raise ApiError(409, "CANCELLED")  # 이미 초기화한 대화의 늦은 요청
    session_id = ticket.data.public_id if ticket.data else None
    accepted = list(ticket.history)
    used_conditions: list[tuple[object, dict]] = []

    def conditions() -> dict | None:
        """이 요청의 세션 생활 조건. 쓰기로 한 값을 기억해 두고 외부 호출·답하기 전에 그대로인지 다시 확인한다."""
        if ticket.data is None:
            return None
        current = store.resolve(tokens, touch=False, expected=session_id).data
        if current is None or current.conditions is None:
            return None
        used_conditions.append((current, current.conditions))
        return current.conditions

    def guard() -> None:
        """이전 대화·생활 조건을 쓰는 요청은 세션·대화·조건이 그대로일 때만 계속한다."""
        if accepted and not store.chat_alive(tokens, ticket):
            alive = ticket.data is not None and store.resolve(tokens, touch=False, expected=session_id).data is ticket.data
            raise ApiError(409, "CANCELLED") if alive else _closed([session_id] if session_id else [])
        if used_conditions:
            current = store.resolve(tokens, touch=False, expected=session_id).data
            if current is None:
                raise _closed([session_id] if session_id else [])
            if any(current is not data or current.conditions is not snapshot for data, snapshot in used_conditions):
                raise ApiError(409, "CANCELLED")  # 세션은 그대로이고 생활 조건만 바뀌었다. 이전 조건으로 만든 답은 돌려주지 않는다.

    try:
        try:
            future = service.pool.submit(lambda: service.ask(
                query, [HistoryTurn(q, a) for q, a in accepted], conditions=conditions, scope=scope, guard=guard,
            ))
        except Busy:
            raise ApiError(503, "AI_UNAVAILABLE", retryable=True) from None
        try:
            reply = future.result(timeout=max(0.0, min(DEADLINE_S, scope.remaining())) + _GRACE_S)
        except FutureTimeout:
            # 남은 단계를 멈추고 진행 중인 연결을 닫는다. 결과는 쓰지 않는다. 전송 확인이 끝나기를 기다리지 않는다(H7 4차):
            # 확인 중인 전송은 확인 뒤 쓰기 직전에 취소를 보고 보내지 않으며, 끝나지 않은 작업은 끝날 때까지 작업 한도를 차지한다.
            scope.cancel("timeout", wait=False)
            raise ApiError(504, "TIMEOUT", retryable=True) from None
        except AIError as exc:
            raise _session_error(store, tokens, ticket, scope, exc) from None
        except Cancelled as exc:
            raise _session_error(store, tokens, ticket, scope, AIError("cancelled" if exc.reason == "cancelled" else "timeout")) from None
        scope.check()
        guard()
    except Cancelled as exc:
        raise _session_error(store, tokens, ticket, scope, AIError("cancelled" if exc.reason == "cancelled" else "timeout")) from None
    finally:
        store.end_chat(ticket, scope)
    saved = ticket.data is not None and store.commit_chat(tokens, ticket, query, reply.answer)
    if ticket.data is not None and not saved:
        # 답하는 사이 세션이 끝났거나 대화를 초기화했다. 늦은 답을 새 세션·새 대화에 반영하지 않는다.
        raise _session_error(store, tokens, ticket, scope, AIError("cancelled"))
    identify(response, session_id)
    return reply.body(request.app.state.feedback.issue(reply.intent)) | {"conversationId": ticket.conversation if saved else None}


def _session_error(store, tokens, ticket, scope, exc: AIError) -> ApiError:
    """취소된 이유에 맞는 오류. 세션이 끝났으면 401(끝난 세션 식별자), 세션은 그대로인데 대화만 초기화됐으면 409."""
    if exc.kind != "cancelled":
        return api_error(exc)
    if ticket.data is None:
        return ApiError(401, "SESSION_EXPIRED")
    alive = store.resolve(tokens, touch=False, expected=ticket.data.public_id).data is ticket.data
    return ApiError(409, "CANCELLED") if alive else _closed([ticket.data.public_id])


@router.post("/api/chat/conversation/reset", status_code=204, summary="새 대화: 서버의 이전 대화 맥락을 지운다")
def reset_conversation(body: ChatResetRequest, request: Request):
    found = request.app.state.sessions.reset_conversation(session_tokens(request), body.conversationId, expected_session(request))
    response = Response(status_code=204)
    # 세션이 이미 끝났으면 지울 맥락도 없다. 성공으로 본다(이전 대화 식별자는 어차피 쓸 수 없다).
    return identify(response, found.session_id, found.closed)
