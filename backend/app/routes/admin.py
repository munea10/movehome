"""관리자 API(FR-018, NFR-007, UC-008 E2).

실제 관리자 인증(서버 세션·로그인 시도 제한·CSRF)이 아직 없으므로 /api/admin 아래 모든 요청을 403 FORBIDDEN으로 거부한다.
프론트 Mock 인증은 서버 인증으로 인정하지 않는다(서버는 Mock 표시나 클라이언트 상태를 신뢰하지 않음).
"""
from fastapi import APIRouter

from app.errors import error_response

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], status_code=403, summary="관리자 인증 구현 전: 항상 접근 거부")
def admin_denied(path: str):  # noqa: ARG001 - 경로 값은 쓰지 않는다.
    return error_response(403, "FORBIDDEN")
