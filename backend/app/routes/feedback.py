"""답변 피드백 POST /api/feedback (FR-019).

본문 {messageId, helpful}만 받는다. 서버가 서명해 발급한 답변 ID만 받으며(app/feedback.py), 저장하는 값은
답변 ID·도움 여부·답변 종류(집계용)·저장 시각뿐이다. 질문·답변 본문·이미지·세션·쿠키·IP·사용자 식별 정보는 저장하지 않는다.
같은 답변 ID는 처음 받은 값만 저장한다(중복이면 409 ALREADY_SUBMITTED). 저장 실패는 상담 응답과 별개다(프론트가 따로 보냄).
"""
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from app.errors import ApiError
from app.schemas import Strict

router = APIRouter(tags=["feedback"])


class FeedbackBody(Strict):
    messageId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    helpful: StrictBool


@router.post("/api/feedback", summary="답변 피드백 FR-019")
def submit(body: FeedbackBody, request: Request) -> dict:
    kind = request.app.state.feedback.kind_of(body.messageId)
    if kind is None:
        raise ApiError(400, "INVALID_INPUT")  # 서버가 발급하지 않았거나 만료(재시작)된 답변 ID
    with request.app.state.db.connection() as conn:
        row = conn.execute(
            """INSERT INTO answer_feedback (message_id, helpful, answer_kind) VALUES (%s, %s, %s)
               ON CONFLICT (message_id) DO NOTHING RETURNING id""",
            (body.messageId, body.helpful, kind),
        ).fetchone()
    if row is None:
        raise ApiError(409, "ALREADY_SUBMITTED")
    return {"saved": True}
