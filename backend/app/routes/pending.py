"""계약 초안에 있으나 아직 구현하지 않은 엔드포인트.

정상 데이터나 가짜 성공을 돌려주지 않도록 501 NOT_IMPLEMENTED만 응답한다. 요청 본문(질의·이미지·조건)은 읽지 않는다.
"""
from fastapi import APIRouter

from app.errors import error_response

router = APIRouter(tags=["not-implemented"])

PENDING = [
    ("POST", "/api/chat", "텍스트 상담 FR-001~005 (AI 연동 단계)"),
    ("POST", "/api/chat/image", "이미지 질의 FR-012~014 (VLM 연동 단계)"),
    ("POST", "/api/neighborhoods/recommend", "동네 추천 FR-007·008"),
    ("POST", "/api/neighborhoods/compare", "동네 비교 FR-009"),
    ("GET", "/api/locations/suggest", "위치 자동완성 UC-006 E2"),
    ("POST", "/api/benefits", "혜택 목록 FR-010"),
    ("GET", "/api/benefits/{benefit_id}", "혜택 상세 FR-011"),
    ("POST", "/api/schools/search", "학교 조회 FR-015·016"),
    ("GET", "/api/data-sources", "데이터 출처 FR-017 (수집 기준일 연동 후)"),
    ("POST", "/api/feedback", "답변 피드백 FR-019 (실제 답변 ID 발급 후)"),
]


def _not_implemented():
    return error_response(501, "NOT_IMPLEMENTED")


for method, path, summary in PENDING:
    router.add_api_route(path, _not_implemented, methods=[method], summary=f"미구현: {summary}", status_code=501)
