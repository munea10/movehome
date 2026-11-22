"""익명 세션과 생활 조건(FR-006, UC-006, NFR-003).

GET    /api/session/conditions  → {conditions: LivingConditions | null}  (만료된 세션이면 401 SESSION_EXPIRED)
PUT    /api/session/conditions  → 204. 세션이 없거나 만료됐으면 새 세션을 만들고 쿠키를 준다.
DELETE /api/session/conditions  → 204. 생활 조건만 지운다(대화 맥락은 유지).
DELETE /api/session             → 204. 세션 전체(생활 조건·대화 맥락)를 지우고 쿠키를 없앤다.
"""
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.errors import error_response
from app.schemas import ConditionsResponse, LivingConditions
from app.sessions import SessionStore

router = APIRouter(prefix="/api/session", tags=["session"])


def _store(request: Request) -> SessionStore:
    return request.app.state.sessions


def _token(request: Request) -> str | None:
    return request.cookies.get(request.app.state.settings.session_cookie_name)


def set_session_cookie(request: Request, response: Response, token: str) -> None:
    settings = request.app.state.settings
    # Max-Age 없는 세션 쿠키: 브라우저를 닫으면 사라진다. 서버 데이터는 30분 미사용 시 삭제된다.
    response.set_cookie(
        settings.session_cookie_name, token, httponly=True, secure=settings.session_cookie_secure, samesite="lax", path="/api",
    )


def clear_session_cookie(request: Request, response: Response) -> None:
    settings = request.app.state.settings
    response.delete_cookie(settings.session_cookie_name, path="/api", httponly=True, secure=settings.session_cookie_secure, samesite="lax")


@router.get("/conditions", response_model=ConditionsResponse)
def get_conditions(request: Request):
    token = _token(request)
    found = _store(request).lookup(token)
    if found.status == "expired":
        response = error_response(401, "SESSION_EXPIRED")
        clear_session_cookie(request, response)
        return response
    response = JSONResponse({"conditions": found.data.conditions if found.data else None})
    if found.status == "missing" and token:
        clear_session_cookie(request, response)
    return response


@router.put("/conditions", status_code=204)
def put_conditions(body: LivingConditions, request: Request):
    store = _store(request)
    found = store.lookup(_token(request))
    response = Response(status_code=204)
    if found.status == "active" and found.data is not None:
        data = found.data
    else:
        # 세션이 없거나 만료됨: 이전 데이터는 이미 지워졌으므로 새 세션으로 저장한다.
        token, data = store.create()
        set_session_cookie(request, response, token)
    data.conditions = body.to_session()
    return response


@router.delete("/conditions", status_code=204)
def delete_conditions(request: Request):
    found = _store(request).lookup(_token(request))
    if found.data is not None:
        found.data.conditions = None
    return Response(status_code=204)


@router.delete("", status_code=204)
def end_session(request: Request):
    token = _token(request)
    _store(request).delete(token)
    response = Response(status_code=204)
    if token:
        clear_session_cookie(request, response)
    return response
