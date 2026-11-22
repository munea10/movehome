"""상태 확인. 연결 문자열·오류 원문은 응답에 넣지 않는다."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])


@router.get("/api/health/live")
def live() -> dict:
    """프로세스 생존 확인(DB와 무관)."""
    return {"status": "ok"}


@router.get("/api/health")
def health(request: Request) -> JSONResponse:
    """준비 상태: PostgreSQL과 ChromaDB 연결을 확인한다. 하나라도 문제가 있으면 503."""
    state = request.app.state
    database = "not_configured" if not state.db.configured else "ok" if state.db.ping() else "unavailable"
    vector = state.vector.status()
    ok = database == "ok" and vector == "ok"
    body = {"status": "ok" if ok else "degraded", "database": database, "vectorStore": vector}
    return JSONResponse(body, status_code=200 if ok else 503)
