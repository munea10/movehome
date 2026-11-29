"""익명 세션과 생활 조건(FR-006, UC-006, NFR-003).

POST   /api/session             → 204. 살아 있는 세션이 없으면 새 세션을 만들고 쿠키를 준다(멱등, 개인정보 없음).
                                   요청이 묶인 세션(X-MoveHome-Session)을 밝혔는데 그 세션이 끝났으면 새로 만들지 않고 401(C2 5차).
GET    /api/session/conditions  → {conditions: LivingConditions | null}  (만료된 세션이면 401 SESSION_EXPIRED)
PUT    /api/session/conditions  → 204. 살아 있는 세션에만 저장한다. 세션이 없거나 종료·만료됐으면 저장하지 않고 401 SESSION_EXPIRED.
DELETE /api/session/conditions  → 204. 생활 조건만 지운다(대화 맥락은 유지).
DELETE /api/session             → 204. 세션 전체(생활 조건·대화 맥락)를 지우고 쿠키를 없앤다. 진행 중인 상담·사진 요청도 취소한다.
                                   초기화 세대를 바꾼다(app/session_generation.py).

쿠키 이름은 세션마다 다르다(`<session_cookie_name>_<공개 식별자>`). 응답은 자기 요청에 실린 끝난 세션의 쿠키만 이름으로 지우므로,
늦게 도착한 응답이 그 사이 만들어진 새 세션의 쿠키를 지우거나 덮어쓰지 않는다.
새 세션 시작(POST)과 저장(PUT)을 나누어, 종료 전에 보낸 저장이 언제 도착해도 지운 조건을 되살리지 못한다.

세션 식별 머리글(팀 합의 전 확장, 이전 클라이언트는 보내지 않아도 된다)
- 요청 X-MoveHome-Session: 이 요청이 쓰려는 세션의 공개 식별자. 주면 그 세션이 살아 있을 때만 읽고 쓰며, 다른 세션으로 대신하지 않는다.
- 응답 X-MoveHome-Session: 이 요청이 쓴 세션의 공개 식별자(없으면 빈 값).
- 응답 X-MoveHome-Session-Closed: 끝난(만료·종료·정리) 세션의 공개 식별자 목록(쉼표 구분).
공개 식별자는 토큰의 해시 일부라 토큰을 알아낼 수 없고, 개인정보가 아니다.

세션 시작 무효화(C2 4차, 팀 합의 전 확장. 보내지 않는 이전 클라이언트는 이전과 같다)
- 요청 X-MoveHome-Start(POST /api/session): 이 시작 1회의 일회용 무작위 값(16바이트 16진수). 탭이 시작할 때마다 새로 만든다.
- 요청 X-MoveHome-Start-Revoke(DELETE /api/session, DELETE /api/session/starts): 종료 때 아직 끝나지 않은(종료 전에 시작한) 시작 값 목록.
  그 값으로 이미 만든 세션은 종료로 닫고(Closed에 알림), 아직 도착하지 않은 시작은 도착해도 세션을 만들지 않고 401 SESSION_EXPIRED.
  그래서 종료 뒤 늦게 도착한 시작 응답의 쿠키로는 종료 전 초안을 저장하거나 되살릴 수 없다. 종료 뒤 새로 시작한 값은 영향이 없다.
- DELETE /api/session/starts → 204. 시작 값만 무효화한다(쿠키의 세션은 건드리지 않는다: 그 사이 새로 시작한 세션을 지우지 않는다).
"""
from collections.abc import Iterable

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.errors import error_response
from app.schemas import ConditionsResponse, LivingConditions
from app.session_generation import request_generation, rotate_generation
from app.sessions import MAX_STARTS_PER_REVOKE, Resolved, SessionStore, SessionStoreFull, is_public_id, is_start, is_token, public_id

router = APIRouter(prefix="/api/session", tags=["session"])
SESSION_HEADER = "X-MoveHome-Session"
CLOSED_HEADER = "X-MoveHome-Session-Closed"
MOVED_HEADER = "X-MoveHome-Session-Moved"  # 합쳐진 빈 세션: '이전,남은' 쌍을 ';'로 구분
START_HEADER = "X-MoveHome-Start"
REVOKE_HEADER = "X-MoveHome-Start-Revoke"


def _store(request: Request) -> SessionStore:
    return request.app.state.sessions


def cookie_name(request: Request, token: str) -> str:
    return f"{request.app.state.settings.session_cookie_name}_{public_id(token)}"


def session_tokens(request: Request) -> list[str]:
    """요청에 실린 세션 토큰. 이름이 토큰과 맞지 않는 쿠키는 무시한다."""
    prefix = f"{request.app.state.settings.session_cookie_name}_"
    return [v for k, v in request.cookies.items() if k.startswith(prefix) and is_token(v) and k == cookie_name(request, v)]


def expected_session(request: Request) -> str | None:
    """요청이 기대하는 세션. 형식이 틀리면 없는 것으로 보지 않고 '끝난 세션'으로 다루도록 그대로 돌려준다."""
    value = request.headers.get(SESSION_HEADER)
    if value is None or value == "":
        return None
    return value if is_public_id(value) else "0" * 16


def set_session_cookie(request: Request, response: Response, token: str) -> None:
    settings = request.app.state.settings
    # Max-Age 없는 세션 쿠키: 브라우저를 닫으면 사라진다. 서버 데이터는 30분 미사용 시 삭제된다.
    response.set_cookie(
        cookie_name(request, token), token, httponly=True, secure=settings.session_cookie_secure, samesite="lax", path="/api",
    )


def clear_session_cookies(request: Request, response: Response, tokens: Iterable[str]) -> None:
    settings = request.app.state.settings
    for token in tokens:
        response.delete_cookie(cookie_name(request, token), path="/api", httponly=True, secure=settings.session_cookie_secure, samesite="lax")


def identify(response: Response, session_id: str | None, closed: Iterable[str] = ()) -> Response:
    response.headers[SESSION_HEADER] = session_id or ""
    closed = [c for c in closed if c != session_id]
    if closed:
        response.headers[CLOSED_HEADER] = ",".join(closed)
    return response


def finish(request: Request, response: Response, found: Resolved) -> Response:
    clear_session_cookies(request, response, found.dead)
    moved = found.moved or getattr(request.state, "session_moved", ())
    if moved:
        response.headers[MOVED_HEADER] = ";".join(f"{old},{new}" for old, new in moved)
        clear_session_cookies(request, response, [t for t in session_tokens(request) if public_id(t) in {old for old, _ in moved}])
    return identify(response, found.session_id, found.closed)


def revoked_starts(request: Request) -> list[str]:
    values = [v.strip() for v in request.headers.get(REVOKE_HEADER, "").split(",")]
    return [v for v in values if is_start(v)][:MAX_STARTS_PER_REVOKE]


@router.post("", status_code=204)
def start_session(request: Request):
    start = request.headers.get(START_HEADER)
    try:
        found = _store(request).start(session_tokens(request), start if is_start(start) else None, expected_session(request),
                                      generation=request_generation(request))
    except SessionStoreFull:
        # 기존 사용자의 생활 조건·대화를 지우지 않고 새 세션만 거부한다(잠시 뒤 다시 시도, 30분 미사용 세션이 정리되면 자리가 난다).
        return error_response(503, "SERVICE_UNAVAILABLE")
    if found.revoked:
        # 종료 전에 시작해 종료 뒤에 도착한 시작: 세션을 만들지도 돌려주지도 않는다(쿠키·다른 세션은 건드리지 않음).
        return identify(error_response(401, "SESSION_EXPIRED"), None)
    if found.refused:
        # 이 탭이 묶인 세션이 이미 끝났다(초기화·만료, C2 5차): 새 세션을 만들지 않는다. 탭은 끝난 세션을 알고 데이터를 지운다.
        return finish(request, error_response(401, "SESSION_EXPIRED"), found)
    response = Response(status_code=204)
    if found.new_token:
        set_session_cookie(request, response, found.new_token)
    return finish(request, response, found)


@router.get("/conditions", response_model=ConditionsResponse)
def get_conditions(request: Request):
    expected = expected_session(request)
    found = _store(request).resolve(session_tokens(request), expected=expected)
    if found.data is None and found.expired:
        response = error_response(401, "SESSION_EXPIRED")
    else:
        response = JSONResponse({"conditions": found.data.conditions if found.data else None})
    return finish(request, response, found)


@router.put("/conditions", status_code=204)
def put_conditions(body: LivingConditions, request: Request):
    found = _store(request).save_conditions(session_tokens(request), body.to_session(), expected_session(request),
                                            generation=request_generation(request))
    response = Response(status_code=204) if found.data is not None else error_response(401, "SESSION_EXPIRED")
    return finish(request, response, found)


@router.delete("/conditions", status_code=204)
def delete_conditions(request: Request):
    expected = expected_session(request)
    found = _store(request).clear_conditions(session_tokens(request), expected)
    # 기대한 세션이 이미 끝났으면 지울 것도 없다(서버 데이터는 이미 지워졌다). 프론트가 알 수 있게 401로 알린다.
    response = error_response(401, "SESSION_EXPIRED") if expected is not None and found.data is None else Response(status_code=204)
    return finish(request, response, found)


@router.delete("", status_code=204)
def end_session(request: Request):
    tokens = session_tokens(request)
    # 종료 전에 시작해 아직 끝나지 않은 시작(다른 탭)을 먼저 무효화한다: 그 응답의 쿠키가 늦게 와도 쓸 수 없다(C2 4차).
    generations = rotate_generation(request)
    revoked = _store(request).revoke_starts(revoked_starts(request))
    ended = [i for i in (_store(request).delete(token) for token in tokens) if i]
    response = Response(status_code=204)
    clear_session_cookies(request, response, tokens)
    return identify(response, None, list(dict.fromkeys([*ended, *revoked, *generations])))


@router.delete("/starts", status_code=204)
def revoke_session_starts(request: Request):
    """종료 전에 시작한 이 탭의 시작들을 무효화한다(종료를 알게 된 탭이 보낸다). 쿠키의 세션은 건드리지 않는다."""
    closed = _store(request).revoke_starts(revoked_starts(request))
    return identify(Response(status_code=204), None, closed)
