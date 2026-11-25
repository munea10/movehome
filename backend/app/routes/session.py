"""익명 세션과 생활 조건(FR-006, UC-006, NFR-003).

POST   /api/session             → 204. 살아 있는 세션이 없으면 새 세션을 만들고 쿠키를 준다(멱등, 개인정보 없음).
GET    /api/session/conditions  → {conditions: LivingConditions | null}  (만료된 세션이면 401 SESSION_EXPIRED)
PUT    /api/session/conditions  → 204. 살아 있는 세션에만 저장한다. 세션이 없거나 종료·만료됐으면 저장하지 않고 401 SESSION_EXPIRED.
DELETE /api/session/conditions  → 204. 생활 조건만 지운다(대화 맥락은 유지).
DELETE /api/session             → 204. 세션 전체(생활 조건·대화 맥락)를 지우고 쿠키를 없앤다.

쿠키 이름은 세션마다 다르다(`<session_cookie_name>_<공개 식별자>`). 응답은 자기 요청에 실린 끝난 세션의 쿠키만 이름으로 지우므로,
늦게 도착한 응답이 그 사이 만들어진 새 세션의 쿠키를 지우거나 덮어쓰지 않는다.
새 세션 시작(POST)과 저장(PUT)을 나누어, 종료 전에 보낸 저장이 언제 도착해도 지운 조건을 되살리지 못한다.
"""
from collections.abc import Iterable

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.errors import error_response
from app.schemas import ConditionsResponse, LivingConditions
from app.sessions import SessionStore, is_token, public_id

router = APIRouter(prefix="/api/session", tags=["session"])


def _store(request: Request) -> SessionStore:
    return request.app.state.sessions


def cookie_name(request: Request, token: str) -> str:
    return f"{request.app.state.settings.session_cookie_name}_{public_id(token)}"


def session_tokens(request: Request) -> list[str]:
    """요청에 실린 세션 토큰. 이름이 토큰과 맞지 않는 쿠키는 무시한다."""
    prefix = f"{request.app.state.settings.session_cookie_name}_"
    return [v for k, v in request.cookies.items() if k.startswith(prefix) and is_token(v) and k == cookie_name(request, v)]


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


@router.post("", status_code=204)
def start_session(request: Request):
    found = _store(request).start(session_tokens(request))
    response = Response(status_code=204)
    clear_session_cookies(request, response, found.dead)
    if found.new_token:
        set_session_cookie(request, response, found.new_token)
    return response


@router.get("/conditions", response_model=ConditionsResponse)
def get_conditions(request: Request):
    found = _store(request).resolve(session_tokens(request))
    if found.data is None and found.expired:
        response = error_response(401, "SESSION_EXPIRED")
    else:
        response = JSONResponse({"conditions": found.data.conditions if found.data else None})
    clear_session_cookies(request, response, found.dead)
    return response


@router.put("/conditions", status_code=204)
def put_conditions(body: LivingConditions, request: Request):
    found = _store(request).save_conditions(session_tokens(request), body.to_session())
    response = Response(status_code=204) if found.data is not None else error_response(401, "SESSION_EXPIRED")
    clear_session_cookies(request, response, found.dead)
    return response


@router.delete("/conditions", status_code=204)
def delete_conditions(request: Request):
    found = _store(request).clear_conditions(session_tokens(request))
    response = Response(status_code=204)
    clear_session_cookies(request, response, found.dead)
    return response


@router.delete("", status_code=204)
def end_session(request: Request):
    tokens = session_tokens(request)
    for token in tokens:
        _store(request).delete(token)
    response = Response(status_code=204)
    clear_session_cookies(request, response, tokens)
    return response
