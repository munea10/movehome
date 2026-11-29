"""관리자 API(FR-018·019 집계, NFR-007, UC-008). 인증·권한은 서버가 확인한다(프론트 화면 숨김에 기대지 않음).

비활성(ADMIN_ENABLED=false, DB 없음, 활성 계정 없음)이면 /api/admin 아래 모든 요청이 403 FORBIDDEN이다(로그인 포함).
- POST /api/admin/login {username, password} → {authenticated, csrfToken, expiresAt} + 세션 쿠키. 실패 401(사유 구분 없음), 실패 과다 429.
- POST /api/admin/logout(CSRF) → 204, GET /api/admin/session → {authenticated, username, expiresAt}
- GET /api/admin/datasets → 데이터 종류별 상태·마지막 성공·기준일·처리 건수·실패 사유·다음 예약
- POST /api/admin/jobs {dataset}(CSRF) → 202 작업, GET /api/admin/jobs/{id}, GET /api/admin/jobs(최근 이력)
- GET /api/admin/feedback → 답변 종류별 도움됨/안 됨 수(개인 식별 정보 없음), GET /api/admin/usage → 외부 호출 수(오늘)
쿠키는 Path=/api/admin, HttpOnly, SameSite=Strict, 운영은 Secure. 상태 변경 요청은 X-MoveHome-Admin-CSRF 머리글이 필요하다.
"""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from app.admin_auth import COOKIE, COOKIE_PATH, CSRF_HEADER, AdminSession, LoginFailed, LoginThrottled
from app.admin_jobs import DATASETS, UNAVAILABLE_TEXT, JobBusy, JobStartFailed, JobUnavailable, job_body
from app.errors import ApiError
from app.quota import KST, kst_day, usage_rows
from app.scheduler import MANUAL_NOTE, next_due
from app.schemas import Strict

router = APIRouter(prefix="/api/admin", tags=["admin"])
_SAFE = {"GET", "HEAD", "OPTIONS"}


class LoginBody(Strict):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=100)


class JobBody(Strict):
    dataset: Literal["benefits", "rent", "stations", "waste", "schools", "documents", "rent_csv", "admin_dongs", "benefits_index",
                     "documents_index"]


def enabled(request: Request) -> None:
    if not request.app.state.admin_auth.available():
        raise ApiError(403, "FORBIDDEN")


def admin(request: Request) -> AdminSession:
    """인증된 관리자만. 상태 변경 요청은 CSRF 토큰까지 확인한다."""
    enabled(request)
    auth = request.app.state.admin_auth
    session = auth.resolve(request.cookies.get(COOKIE))
    if session is None:
        raise ApiError(401, "UNAUTHORIZED", headers={"Set-Cookie": _clear_cookie(request)})
    if request.method not in _SAFE and not auth.csrf_ok(session, request.headers.get(CSRF_HEADER)):
        raise ApiError(403, "FORBIDDEN")
    return session


def _cookie(request: Request, value: str, max_age: int) -> str:
    secure = "; Secure" if request.app.state.settings.session_cookie_secure else ""
    return f"{COOKIE}={value}; Path={COOKIE_PATH}; Max-Age={max_age}; HttpOnly; SameSite=Strict{secure}"


def _clear_cookie(request: Request) -> str:
    return _cookie(request, "", 0)


@router.post("/login", summary="관리자 로그인 NFR-007", dependencies=[Depends(enabled)])
def login(body: LoginBody, request: Request, response: Response) -> dict:
    try:
        result = request.app.state.admin_auth.login(body.username, body.password)
    except LoginThrottled:
        raise ApiError(429, "TOO_MANY_REQUESTS", retryable=True, headers={"Retry-After": "600"}) from None
    except LoginFailed:
        raise ApiError(401, "UNAUTHORIZED") from None
    response.headers["Set-Cookie"] = _cookie(request, result.token, result.max_age)
    return {"authenticated": True, "csrfToken": result.csrf, "expiresAt": result.expires_at.isoformat()}


@router.post("/logout", status_code=204, summary="관리자 로그아웃")
def logout(request: Request, session: AdminSession = Depends(admin)) -> Response:
    request.app.state.admin_auth.logout(session)
    return Response(status_code=204, headers={"Set-Cookie": _clear_cookie(request)})


@router.get("/session", summary="관리자 세션 확인")
def current(session: AdminSession = Depends(admin)) -> dict:
    return {"authenticated": True, "username": session.username, "expiresAt": session.expires_at.isoformat()}


@router.get("/datasets", summary="데이터 종류별 수집 상태 FR-018")
def datasets(request: Request, _: AdminSession = Depends(admin)) -> dict:
    jobs = request.app.state.jobs
    scheduler = request.app.state.scheduler
    now = datetime.now(KST)
    with request.app.state.db.connection() as conn:
        latest = {r["dataset"]: r for r in conn.execute("SELECT DISTINCT ON (dataset) * FROM collection_jobs ORDER BY dataset, created_at DESC")}
        success = {r["dataset"]: r for r in conn.execute(
            "SELECT DISTINCT ON (dataset) * FROM collection_jobs WHERE status = 'succeeded' ORDER BY dataset, finished_at DESC")}
        sources = {r["id"]: r for r in conn.execute("SELECT id, base_date, collected_at FROM data_sources")}
        runs = scheduler.last_runs(conn)
    items = []
    for dataset, spec in DATASETS.items():
        reason = jobs.unavailable(dataset)
        policy = scheduler.policies.get(dataset)
        source = sources.get(spec.source_id) or {}
        last, ok = latest.get(dataset), success.get(dataset)
        run = runs.get(dataset)
        items.append({
            "dataset": dataset, "dataId": spec.source_id, "name": spec.name, "kind": spec.kind, "cycle": spec.cycle,
            "runnable": reason is None, "unavailableReason": reason, "unavailableText": UNAVAILABLE_TEXT.get(reason) if reason else None,
            "status": last["status"] if last else "never",
            "lastJob": job_body(last) if last else None,
            "lastSuccessAt": ok["finished_at"].isoformat() if ok else None,
            "lastProcessedCount": ok["processed_count"] if ok else None,
            # 기준일·수집일은 성공한 수집만 바꾼다(실패한 시도는 반영하지 않음).
            "sourceBaseDate": source["base_date"].isoformat() if source.get("base_date") else None,
            "sourceCollectedAt": source["collected_at"].isoformat() if source.get("collected_at") else None,
            "schedule": {
                "automatic": policy is not None, "enabled": scheduler.enabled and policy is not None,
                "policy": policy.label() if policy else MANUAL_NOTE.get(dataset, "자동 갱신 대상이 아니에요."),
                "nextRunAt": next_due(policy, now).isoformat() if policy and scheduler.enabled else None,
                "lastRun": {"slot": run["slot"], "outcome": run["outcome"], "skipCode": run["skip_code"]} if run else None,
            },
        })
    return {"items": items, "schedulerEnabled": scheduler.enabled}


@router.post("/jobs", status_code=202, summary="갱신 실행 FR-018")
def start_job(body: JobBody, request: Request, session: AdminSession = Depends(admin)) -> dict:
    try:
        job = request.app.state.jobs.start(body.dataset, "manual", requested_by=session.account_id)
    except JobUnavailable as exc:
        raise ApiError(409, "JOB_UNAVAILABLE", headers={"X-Job-Unavailable": exc.code}) from None
    except JobBusy:
        raise ApiError(409, "CONFLICT") from None
    except JobStartFailed:
        raise ApiError(503, "SERVICE_UNAVAILABLE") from None
    return job_body(job)


@router.get("/jobs", summary="최근 수집 이력")
def list_jobs(request: Request, limit: int = Query(20, ge=1, le=100), _: AdminSession = Depends(admin)) -> dict:
    with request.app.state.db.connection() as conn:
        rows = conn.execute("SELECT * FROM collection_jobs ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()
    return {"items": [job_body(r) for r in rows]}


@router.get("/jobs/{job_id}", summary="작업 상태")
def get_job(job_id: str, request: Request, _: AdminSession = Depends(admin)) -> dict:
    try:
        uuid = UUID(job_id)
    except ValueError:
        raise ApiError(404, "NOT_FOUND") from None
    with request.app.state.db.connection() as conn:
        row = conn.execute("SELECT * FROM collection_jobs WHERE id = %s", (uuid,)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND")
    return job_body(row)


@router.get("/feedback", summary="답변 피드백 집계 FR-019")
def feedback_summary(request: Request, _: AdminSession = Depends(admin)) -> dict:
    """답변 종류별 건수만. 답변 ID·시각 목록은 돌려주지 않는다."""
    with request.app.state.db.connection() as conn:
        rows = conn.execute(
            """SELECT coalesce(answer_kind, 'unknown') AS kind, count(*) FILTER (WHERE helpful) AS helpful,
                      count(*) FILTER (WHERE NOT helpful) AS not_helpful
               FROM answer_feedback GROUP BY 1 ORDER BY 1"""
        ).fetchall()
    kinds = [{"kind": r["kind"], "helpful": r["helpful"], "notHelpful": r["not_helpful"]} for r in rows]
    return {"helpful": sum(k["helpful"] for k in kinds), "notHelpful": sum(k["notHelpful"] for k in kinds), "byKind": kinds}


@router.get("/usage", summary="외부 API 호출 수(오늘, 한국 날짜)")
def usage(request: Request, _: AdminSession = Depends(admin)) -> dict:
    day = kst_day(datetime.now(KST))
    with request.app.state.db.connection() as conn:
        rows = usage_rows(conn, day)
    return {"day": day.isoformat(), "items": [{"provider": r["provider"], "synthetic": r["synthetic"], "used": r["used"]} for r in rows],
            "note": "서버가 보낸 시도 수예요. 제공자 콘솔의 실제 사용량·과금을 대신하지 않아요."}


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unknown(path: str, request: Request):  # noqa: ARG001 - 경로 값은 쓰지 않는다
    enabled(request)
    raise ApiError(404, "NOT_FOUND")
