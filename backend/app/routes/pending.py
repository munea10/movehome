"""계약 초안에 있으나 아직 구현하지 않은 엔드포인트.

정상 데이터나 가짜 성공을 돌려주지 않도록 501 NOT_IMPLEMENTED만 응답한다. 요청 본문(질의·이미지·조건)은 읽지 않는다.
"""
from fastapi import APIRouter

from app.errors import error_response

router = APIRouter(tags=["not-implemented"])

PENDING: list[tuple[str, str, str]] = []  # 2026-11-29: 위치 자동완성 구현으로 남은 미구현 없음


def _not_implemented():
    return error_response(501, "NOT_IMPLEMENTED")


for method, path, summary in PENDING:
    router.add_api_route(path, _not_implemented, methods=[method], summary=f"미구현: {summary}", status_code=501)
