"""브라우저 초기화 세대. 유효한 쿠키와 탭의 세대 머리글이 일치해야 개인정보 쓰기를 시작한다.

`none`을 보낸 최초 조건 조회나 쿠키가 없는 최초 익명 시작은 빈 세대를 발급할 수 있다.
초기화·만료·재시작으로 등록이 사라진 세대는 거부한다. 쿠키에는 공개 해시를 만들기 위한 임시 무작위 값만 둔다.
"""
import secrets

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import ApiError, error_response
from .sessions import generation_public, is_generation, is_public_id, public_id

GEN_COOKIE = "mh_gen"
GEN_HEADER = "X-MoveHome-Generation"
GEN_RESET_HEADER = "X-MoveHome-Generation-Reset"
NO_GENERATION = "none"
SESSION_PATHS = ("/api/session", "/api/chat")
# 낡은 탭으로는 하지 않는 쓰기(이전 데이터를 서버 세션에 다시 올리는 경로)
GUARDED = {("POST", "/api/session"), ("PUT", "/api/session/conditions"), ("POST", "/api/chat"), ("POST", "/api/chat/image")}


def _state(request: Request) -> dict | None:
    state = getattr(request.state, "generation", None)
    return state if isinstance(state, dict) else None


def rotate_generation(request: Request) -> list[str]:
    """이 요청의 세대를 먼저 폐기하고 응답에 새 세대 쿠키를 예약한다."""
    state = _state(request)
    if state is not None:
        state["rotate"] = True
        return request.app.state.sessions.revoke_generations(state["cookies"])
    return []


def request_generation(request: Request) -> str:
    state = _state(request)
    if state is None or state["accepted"] is None:
        raise ApiError(401, "SESSION_EXPIRED", headers={GEN_RESET_HEADER: "1"})
    return state["accepted"]


def generation_cookie_name(value: str) -> str:
    return f"{GEN_COOKIE}_{generation_public(value)[:16]}"


class GenerationMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 세션을 쓰는 경로(세션·생활 조건·상담·사진 질문)에서만 세대를 다룬다. 다른 API는 그대로 둔다.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        root_path = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        path = path.rstrip("/")
        if not any(path == prefix or path.startswith(prefix + "/") for prefix in SESSION_PATHS):
            await self.app(scope, receive, send)
            return
        application = scope["app"]
        store = application.state.sessions
        settings = application.state.settings
        request = Request(scope)
        # 이름이 값과 맞는 세대 쿠키만(세션 쿠키와 같은 방식)
        cookies = [(k, v) for k, v in request.cookies.items()
                   if k.startswith(GEN_COOKIE + "_") and is_generation(v) and k == generation_cookie_name(v)]
        pubs = {k: generation_public(v) for k, v in cookies}
        revoked = [k for k, pub in pubs.items() if not store.generation_active(pub)]
        live = [pub for k, pub in pubs.items() if k not in revoked]
        claimed = request.headers.get(GEN_HEADER)
        reset = [pub for pub in live if store.generation_reset_born(pub)]
        current = (reset or live)[-1] if live else None
        accepted = claimed if claimed in (reset or live) else None
        endpoint = (scope["method"], path)
        conditions_read = endpoint == ("GET", "/api/session/conditions")
        session_cookie_present = any(name.startswith(settings.session_cookie_name + "_") for name in request.cookies)
        bootstrap = (endpoint == ("POST", "/api/session") and claimed in (None, NO_GENERATION) and not pubs
                     and not session_cookie_present and not request.headers.get("X-MoveHome-Session"))
        stale = (bool(pubs) and not live) or (claimed is not None and claimed != NO_GENERATION and accepted is None)
        if claimed == NO_GENERATION and reset and not conditions_read:
            stale = True
        rejected = stale or (endpoint in GUARDED and accepted is None and not bootstrap)
        issued = None
        if bootstrap and not rejected:
            issued = secrets.token_hex(16)
            accepted = generation_public(issued)
            store.issue_generation(accepted)
        state = {"rotate": False, "accepted": accepted, "cookies": tuple(pubs.values())}
        scope.setdefault("state", {})["generation"] = state
        replacement = None

        async def send_with_generation(message: Message) -> None:
            nonlocal replacement
            if message["type"] == "http.response.body" and replacement is not None:
                if not message.get("more_body", False):
                    await send({**message, "body": replacement.body})
                return
            if message["type"] == "http.response.start":
                value = issued
                gone = list(revoked)
                checked = accepted or (current if conditions_read else None)
                ended = (checked is not None and (endpoint in GUARDED or conditions_read)
                         and not store.generation_active(checked))
                if ended and message["status"] < 400:
                    replacement = error_response(401, "SESSION_EXPIRED", headers={"X-MoveHome-Session": ""})
                    message = {**message, "status": 401, "headers": replacement.raw_headers}
                if state["rotate"]:
                    gone = list(pubs)
                    value = secrets.token_hex(16)
                    store.issue_generation(generation_public(value), reset=True)
                elif conditions_read and claimed == NO_GENERATION and not pubs and message["status"] == 200:
                    value = secrets.token_hex(16)
                    store.issue_generation(generation_public(value))
                reply = generation_public(value) if value else accepted or current
                if reply and not store.generation_active(reply):
                    reply, value = None, None
                if message["status"] >= 400 and issued is not None:
                    value, reply = None, None
                headers = list(message.get("headers", []))
                extra = Response()
                if ended:
                    from .routes.session import clear_session_cookies, session_tokens

                    clear_session_cookies(request, extra, (token for token in session_tokens(request)
                                                          if store.lookup(token, touch=False).data is None))
                for name in gone:  # 이 요청에 실린 무효화된 세대 쿠키만 그 이름으로 지운다
                    extra.delete_cookie(name, path="/api", httponly=True, secure=settings.session_cookie_secure, samesite="lax")
                if value:
                    extra.set_cookie(generation_cookie_name(value), value, httponly=True, secure=settings.session_cookie_secure,
                                     samesite="lax", path="/api")
                headers += [(k, v) for k, v in extra.raw_headers if k == b"set-cookie"]
                headers.append((GEN_HEADER.lower().encode(), (reply or "").encode()))
                if (rejected or ended) and endpoint != ("DELETE", "/api/session") and not any(k == GEN_RESET_HEADER.lower().encode() for k, _ in headers):
                    headers.append((GEN_RESET_HEADER.lower().encode(), b"1"))
                message = {**message, "headers": headers}
            await send(message)

        if rejected and (endpoint in GUARDED or conditions_read):
            # 초기화 전 탭·요청의 쓰기: 아무것도 하지 않는다(본문도 읽지 않음). 탭이 묶인 세션이 있으면 끝난 세션으로 알린다.
            from .routes.session import clear_session_cookies, session_tokens

            expected = request.headers.get("X-MoveHome-Session")
            headers = {"X-MoveHome-Session": ""}
            dead = [token for token in session_tokens(request) if store.lookup(token, touch=False).data is None]
            closed = [public_id(token) for token in dead]
            if is_public_id(expected) and expected not in closed:
                closed.append(expected)
            if closed:
                headers["X-MoveHome-Session-Closed"] = ",".join(closed)
            response = error_response(401, "SESSION_EXPIRED", headers=headers)
            clear_session_cookies(request, response, dead)
            await response(scope, receive, send_with_generation)
            return
        await self.app(scope, receive, send_with_generation)
