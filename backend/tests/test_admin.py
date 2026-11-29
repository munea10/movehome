"""관리자 인증·데이터 갱신·예약 수집·외부 호출 상한·답변 피드백(NFR-007, FR-017~019, UC-008).

모두 테스트 전용 PostgreSQL 임시 스키마와 합성 수집기를 쓴다. 실제 공공데이터·카카오·Groq를 호출하지 않는다.
비밀번호·계정은 시험 안에서 만든 합성 값이다.
"""
import logging
import threading
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.admin_auth import COOKIE, CSRF_HEADER
from app.admin_jobs import DATASETS, locked_job
from app.collectors import CollectError
from app.main import create_app
from app.quota import KST, DailyCallQuota, QuotaExceeded, QuotaUnavailable
from app.repositories import AdminAccountRepository
from app.scheduler import Scheduler, latest_due, next_due, policies
from app.security import hash_password
from tests.conftest import ALLOWED_ORIGIN, make_settings

PASSWORD = "synthetic-Passw0rd!"  # 시험용 합성 비밀번호
ORIGIN = {"Origin": ALLOWED_ORIGIN}
_HASH = hash_password(PASSWORD)


class Synthetic:
    """합성 수집기: 기존 수집기와 같은 잠금·이력 규칙(locked_job)으로 시험 표에 행을 넣는다."""

    def __init__(self, dataset="stations", rows=3, fail=None, gate=None):
        self.dataset, self.rows, self.fail, self.gate, self.calls = dataset, rows, fail, gate, 0

    def __call__(self, conn, trigger):
        self.calls += 1

        def work(c):
            if self.gate is not None:
                self.gate.wait(5)
            c.execute("CREATE TABLE IF NOT EXISTS synthetic_rows (dataset text, v int)")
            c.execute("DELETE FROM synthetic_rows WHERE dataset = %s", (self.dataset,))
            for i in range(self.rows):
                c.execute("INSERT INTO synthetic_rows VALUES (%s, %s)", (self.dataset, i))
            if self.fail:
                raise CollectError(self.fail)
            return self.rows, datetime(2026, 11, 29, tzinfo=KST).date()

        locked_job(conn, self.dataset, trigger, 9_900_000 + list(DATASETS).index(self.dataset), work)


@pytest.fixture
def account(db_conn):
    return AdminAccountRepository(db_conn).create("synthetic.admin", _HASH)


@pytest.fixture
def make(db_conn, pg_schema):
    opened = []

    def build(runners=None, blocked=None, **settings):
        values = {"database_url": pg_schema[1], "admin_enabled": True} | settings
        client = TestClient(create_app(make_settings(**values), job_runners=runners if runners is not None else {}, job_blocked=blocked),
                            base_url="http://testserver")
        client.__enter__()
        opened.append(client)
        return client
    yield build
    for client in opened:
        client.__exit__(None, None, None)


def login(client, username="synthetic.admin", password=PASSWORD):
    return client.post("/api/admin/login", json={"username": username, "password": password}, headers=ORIGIN)


def signed_in(client) -> dict:
    r = login(client)
    assert r.status_code == 200, r.text
    return ORIGIN | {CSRF_HEADER: r.json()["csrfToken"]}


# ── 인증(NFR-007) ─────────────────────────────────────────

def test_disabled_without_setting_or_account(make, db_conn):
    client = make(admin_enabled=False)
    for method, path in (("POST", "/api/admin/login"), ("GET", "/api/admin/datasets"), ("POST", "/api/admin/jobs"), ("GET", "/api/admin/x")):
        r = client.request(method, path, json={"username": "a", "password": "b"}, headers=ORIGIN)
        assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    # 설정은 켰지만 활성 계정이 없으면 비활성
    assert login(make()).status_code == 403


def test_login_success_sets_secure_session_cookie(make, account):
    client = make(session_cookie_secure=True)
    r = login(client)
    assert r.status_code == 200 and r.json()["authenticated"] is True and len(r.json()["csrfToken"]) >= 40
    cookie = r.headers["set-cookie"]
    for part in ("HttpOnly", "SameSite=Strict", "Path=/api/admin", "Secure", "Max-Age=28800"):
        assert part in cookie
    assert PASSWORD not in r.text and "synthetic.admin" not in r.text
    assert client.get("/api/admin/session").status_code == 401  # Secure 쿠키는 http로 보내지지 않는다
    plain = make()
    login(plain)
    assert plain.get("/api/admin/session").json()["username"] == "synthetic.admin"


def test_tokens_are_stored_only_as_hashes(make, account, db_conn):
    client = make()
    r = login(client)
    token, csrf = client.cookies.get(COOKIE), r.json()["csrfToken"]
    row = db_conn.execute("SELECT * FROM admin_sessions").fetchone()
    assert token not in repr(row) and csrf not in repr(row) and len(row["token_hash"]) == 64


@pytest.mark.parametrize(("username", "password"), [("synthetic.admin", "wrong-password-x"), ("nobody.here", PASSWORD), ("synthetic.admin", "")])
def test_login_failures_are_indistinguishable(make, account, username, password):
    r = login(make(), username, password)
    assert r.status_code in (400, 401) and "set-cookie" not in {k.lower() for k in r.headers}
    if r.status_code == 401:
        assert r.json() == {"code": "UNAUTHORIZED", "message": r.json()["message"], "retryable": False}


def test_account_lockout_blocks_even_correct_password(make, account, db_conn):
    client = make(admin_max_failed_attempts=3, admin_lock_minutes=15)
    for _ in range(3):
        assert login(client, password="wrong-password-x").status_code == 401
    assert login(client).status_code == 401  # 잠긴 동안은 맞는 비밀번호도 같은 실패
    db_conn.execute("UPDATE admin_accounts SET locked_until = now() - interval '1 minute', failed_attempts = 0")
    assert login(client).status_code == 200


def test_global_failure_limit_throttles_all_logins(make, account):
    client = make(admin_global_failure_limit=5)
    for i in range(5):
        assert login(client, f"nobody{i}.x", "wrong-password-x").status_code == 401
    r = login(client)
    assert r.status_code == 429 and r.json()["code"] == "TOO_MANY_REQUESTS"


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/api/admin/datasets"), ("GET", "/api/admin/jobs"), ("POST", "/api/admin/jobs"), ("GET", "/api/admin/feedback"),
    ("GET", "/api/admin/usage"), ("POST", "/api/admin/logout"), ("GET", "/api/admin/session"),
])
def test_unauthenticated_requests_are_rejected(make, account, method, path):
    client = make()
    r = client.request(method, path, json={"dataset": "stations"}, headers=ORIGIN)
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"
    client.cookies.set(COOKIE, "forged-token-value", path="/api/admin")
    assert client.request(method, path, json={"dataset": "stations"}, headers=ORIGIN).status_code == 401


def test_state_changes_require_csrf_token_and_allowed_origin(make, account):
    client = make({"stations": Synthetic()})
    headers = signed_in(client)
    assert client.post("/api/admin/jobs", json={"dataset": "stations"}, headers=ORIGIN).status_code == 403  # CSRF 없음
    assert client.post("/api/admin/jobs", json={"dataset": "stations"}, headers=ORIGIN | {CSRF_HEADER: "wrong"}).status_code == 403
    bad_origin = {"Origin": "https://evil.example", CSRF_HEADER: headers[CSRF_HEADER]}
    assert client.post("/api/admin/jobs", json={"dataset": "stations"}, headers=bad_origin).status_code == 403
    assert client.post("/api/admin/jobs", json={"dataset": "stations"}, headers=headers).status_code == 202


def test_idle_and_absolute_expiry_and_logout(make, account, db_conn):
    client = make()
    headers = signed_in(client)
    db_conn.execute("UPDATE admin_sessions SET last_seen_at = now() - interval '31 minutes'")
    assert client.get("/api/admin/session").status_code == 401  # 미사용 30분
    headers = signed_in(client)
    db_conn.execute("UPDATE admin_sessions SET created_at = now() - interval '9 hours', expires_at = now() - interval '1 second' WHERE revoked_at IS NULL")
    assert client.get("/api/admin/session").status_code == 401  # 최대 시간
    headers = signed_in(client)
    token = client.cookies.get(COOKIE)
    r = client.post("/api/admin/logout", headers=headers)
    assert r.status_code == 204 and "Max-Age=0" in r.headers["set-cookie"]
    client.cookies.set(COOKIE, token, path="/api/admin")
    assert client.get("/api/admin/session").status_code == 401  # 폐기된 세션은 다시 쓸 수 없다


def test_new_login_revokes_previous_session(make, account):
    first, second = make(), make()
    signed_in(first)
    signed_in(second)
    assert first.get("/api/admin/session").status_code == 401 and second.get("/api/admin/session").status_code == 200


def test_secrets_never_logged(make, account, caplog):
    caplog.set_level(logging.DEBUG)
    client = make()
    login(client, password="wrong-password-x")
    headers = signed_in(client)
    client.get("/api/admin/datasets")
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert PASSWORD not in logs and "wrong-password" not in logs and "synthetic.admin" not in logs
    assert headers[CSRF_HEADER] not in logs and client.cookies.get(COOKIE) not in logs


# ── 데이터 갱신(FR-018) ─────────────────────────────────────

def job_of(client, headers, dataset):
    return client.post("/api/admin/jobs", json={"dataset": dataset}, headers=headers)


def wait_done(client, job_id, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = client.get(f"/api/admin/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


@pytest.mark.parametrize("bad", ["rent; rm -rf /", "../../etc/passwd", "https://evil.example/x", "DROP TABLE benefits", "kakao", ""])
def test_only_fixed_job_list_is_accepted(make, account, bad):
    client = make({"stations": Synthetic()})
    r = job_of(client, signed_in(client), bad)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_INPUT"


def test_unavailable_jobs_are_not_run_or_recorded_as_success(make, account, db_conn):
    client = make({})  # 이 브랜치 기본: 수집기가 연결되지 않음
    headers = signed_in(client)
    for dataset in DATASETS:
        r = job_of(client, headers, dataset)
        assert r.status_code == 409 and r.json()["code"] == "JOB_UNAVAILABLE"
    assert db_conn.execute("SELECT count(*) AS n FROM collection_jobs").fetchone()["n"] == 0
    items = {i["dataset"]: i for i in client.get("/api/admin/datasets").json()["items"]}
    assert all(not i["runnable"] and i["unavailableText"] for i in items.values()) and items["rent"]["status"] == "never"


def test_default_branch_availability():
    """통합 후: 수집기는 모두 있지만 운영 안전 조건 때문에 관리자·예약 실행은 DATA-01(인증키 있을 때)만 허용한다."""
    jobs = TestClient(create_app(make_settings(database_url=None))).app.state.jobs
    assert {d: jobs.unavailable(d) for d in DATASETS} == {
        "benefits": "KEY_NOT_CONFIGURED", "rent": "SOURCE_INQUIRY_PENDING", "stations": "FILE_SOURCE_MANUAL", "waste": "OPERATION_UNVERIFIED",
        "schools": "KEY_NOT_CONFIGURED", "documents": "LICENSE_REVIEW_PENDING", "rent_csv": "CSV_SNAPSHOT_UNVERIFIED", "admin_dongs": "FILE_SOURCE_MANUAL",
        "benefits_index": "VECTOR_STORE_NOT_CONFIGURED", "documents_index": "LICENSE_REVIEW_PENDING",
    }
    keyed = TestClient(create_app(make_settings(database_url=None, data_go_kr_service_key="synthetic-key"))).app.state.jobs
    assert keyed.unavailable("benefits") is None and all(keyed.unavailable(d) for d in DATASETS if d != "benefits")
    neis = TestClient(create_app(make_settings(database_url=None, neis_api_key="synthetic-neis-key"))).app.state.jobs
    assert neis.unavailable("schools") is None  # DATA-05 결함 수정 후 인증키가 있으면 실행 가능
    indexed = create_app(make_settings(database_url=None, chroma_persist_dir="unused-dir", embedding_dir=".local/models")).state.jobs
    from app.embeddings import model_dir
    expected = None if model_dir(".local/models").is_dir() else "VECTOR_STORE_NOT_CONFIGURED"
    assert indexed.unavailable("benefits_index") == expected and indexed.unavailable("documents_index") == "LICENSE_REVIEW_PENDING"


def test_success_and_failure_history_and_data_kept(make, account, db_conn):
    ok, bad = Synthetic(rows=3), Synthetic(rows=99, fail="SOURCE_PARTIAL")
    runners = {"stations": ok}
    client = make(runners)
    headers = signed_in(client)
    first = wait_done(client, job_of(client, headers, "stations").json()["jobId"])
    assert first["status"] == "succeeded" and first["processedCount"] == 3 and first["baseDate"] == "2026-11-29" and first["trigger"] == "manual"
    runners["stations"] = bad
    second = wait_done(client, job_of(client, headers, "stations").json()["jobId"])
    assert second["status"] == "failed" and second["failureCode"] == "SOURCE_PARTIAL" and second["keptExistingData"] is True
    # 실패한 수집은 반영하지 않는다(기존 3건 유지)
    assert db_conn.execute("SELECT count(*) AS n FROM synthetic_rows WHERE dataset = 'stations'").fetchone()["n"] == 3
    item = next(i for i in client.get("/api/admin/datasets").json()["items"] if i["dataset"] == "stations")
    assert item["status"] == "failed" and item["lastJob"]["failureCode"] == "SOURCE_PARTIAL"
    assert item["lastSuccessAt"] == first["finishedAt"] and item["lastProcessedCount"] == 3
    assert [j["status"] for j in client.get("/api/admin/jobs").json()["items"]] == ["failed", "succeeded"]
    account_id = db_conn.execute("SELECT id FROM admin_accounts").fetchone()["id"]
    assert db_conn.execute("SELECT requested_by FROM collection_jobs LIMIT 1").fetchone()["requested_by"] == account_id


def test_duplicate_run_is_blocked(make, account, db_conn):
    gate = threading.Event()
    client = make({"stations": Synthetic(gate=gate)})
    headers = signed_in(client)
    first = job_of(client, headers, "stations")
    assert first.status_code == 202 and first.json()["status"] in ("queued", "running")
    second = job_of(client, headers, "stations")
    assert second.status_code == 409 and second.json()["code"] == "CONFLICT"
    gate.set()
    assert wait_done(client, first.json()["jobId"])["status"] == "succeeded"
    assert db_conn.execute("SELECT count(*) AS n FROM collection_jobs").fetchone()["n"] == 1


def test_job_lookup_validation(make, account):
    client = make()
    signed_in(client)
    assert client.get("/api/admin/jobs/not-a-uuid").status_code == 404
    assert client.get("/api/admin/jobs/00000000-0000-0000-0000-000000000000").status_code == 404


# ── 예약 수집 ───────────────────────────────────────────────

def test_schedule_policy_slots():
    settings = make_settings()
    p = policies(settings)
    now = datetime(2026, 11, 29, 3, 0, tzinfo=KST)  # 일요일
    assert latest_due(p["benefits"], now) == ("2026-W48", datetime(2026, 11, 23, 4, 0, tzinfo=KST))
    assert next_due(p["benefits"], now) == datetime(2026, 11, 30, 4, 0, tzinfo=KST)
    assert latest_due(p["rent"], now)[0] == "2026-11" and next_due(p["rent"], now) == datetime(2026, 12, 2, 5, 0, tzinfo=KST)
    assert latest_due(p["schools"], now)[0] == "2026-09-10" and next_due(p["schools"], now) == datetime(2027, 3, 10, 3, 0, tzinfo=KST)
    assert set(p) == {"benefits", "rent", "schools"}  # 노선·원천·문서 갱신은 자동 감지하지 않는다


def test_scheduler_runs_each_slot_once_across_workers(make, db_conn):
    runner = Synthetic(dataset="benefits")
    client = make({"benefits": runner}, scheduler_enabled=True)
    state = client.app.state
    other = Scheduler(state.settings, state.db, state.jobs)  # 같은 DB를 쓰는 두 번째 워커
    now = datetime(2026, 11, 30, 4, 5, tzinfo=KST)
    results = []
    threads = [threading.Thread(target=lambda s=s: results.append(s.tick(now))) for s in (state.scheduler, other)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    # 24시간 안에 마감된 회차는 혜택(11-30 04:00)뿐(전월세 11-02·학교 09-10은 보충 범위 밖). 두 워커 중 하나만 처리한다.
    assert sorted(len(r) for r in results) == [0, 1]
    assert state.scheduler.tick(now) == [] and other.tick(now + timedelta(hours=1)) == []  # 재시작·재확인에도 다시 실행하지 않음
    assert [h["dataset"] for h in other.tick(datetime(2026, 12, 2, 5, 10, tzinfo=KST))] == ["rent"]
    runs = {r["dataset"]: r for r in db_conn.execute("SELECT * FROM collection_schedule_runs")}
    assert runs["benefits"]["outcome"] == "started" and runs["benefits"]["job_id"] is not None and runs["benefits"]["slot"] == "2026-W49"
    assert runs["rent"]["outcome"] == "skipped" and runs["rent"]["skip_code"] == "NOT_INTEGRATED"  # 실행 불가는 성공으로 남기지 않음
    job = db_conn.execute("SELECT * FROM collection_jobs").fetchone()
    for _ in range(100):
        job = db_conn.execute("SELECT * FROM collection_jobs").fetchone()
        if job["status"] == "succeeded":
            break
        time.sleep(0.05)
    assert job["trigger"] == "schedule" and job["status"] == "succeeded" and runner.calls == 1


def test_scheduler_skips_stale_slots_and_manual_lock_is_shared(make, db_conn):
    gate = threading.Event()
    runner = Synthetic(dataset="benefits", gate=gate)
    client = make({"benefits": runner}, scheduler_enabled=True, scheduler_catchup_hours=24)
    scheduler = client.app.state.scheduler
    assert scheduler.tick(datetime(2026, 11, 26, 4, 0, tzinfo=KST)) == [d for d in scheduler.tick(datetime(2026, 11, 26, 4, 0, tzinfo=KST))]
    # 마감 후 24시간이 지난 회차(11-23 04:00 → 11-26)는 실행하지 않는다
    assert db_conn.execute("SELECT count(*) AS n FROM collection_schedule_runs WHERE dataset = 'benefits'").fetchone()["n"] == 0
    # 수동 실행 중이면 예약 회차는 같은 잠금 때문에 실행 중으로 건너뛴다
    AdminAccountRepository(db_conn).create("synthetic.admin", _HASH)
    headers = signed_in(client)
    assert job_of(client, headers, "benefits").status_code == 202
    scheduler.tick(datetime(2026, 11, 30, 4, 5, tzinfo=KST))
    run = db_conn.execute("SELECT * FROM collection_schedule_runs WHERE dataset = 'benefits'").fetchone()
    assert run["outcome"] == "skipped" and run["skip_code"] == "ALREADY_RUNNING"
    gate.set()


def test_scheduler_disabled_by_default(make, account):
    client = make()
    headers = signed_in(client)
    body = client.get("/api/admin/datasets", headers=headers).json()
    assert body["schedulerEnabled"] is False and all(i["schedule"]["nextRunAt"] is None for i in body["items"])
    manual = {i["dataset"]: i["schedule"] for i in body["items"]}
    assert manual["stations"]["automatic"] is False and "자동 감지하지 않아요" in manual["stations"]["policy"]


# ── 외부 호출 상한 ─────────────────────────────────────────

def test_daily_quota_is_atomic_under_concurrency(make, db_conn):
    db = make().app.state.db
    quota = DailyCallQuota(db, "synthetic_provider", 7, synthetic=True)
    ok, over = [], []

    def call():
        try:
            ok.append(quota.acquire())
        except QuotaExceeded:
            over.append(1)
    threads = [threading.Thread(target=call) for _ in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(ok) == list(range(1, 8)) and len(over) == 13
    row = db_conn.execute("SELECT * FROM external_call_usage").fetchone()
    assert (row["provider"], row["synthetic"], row["used"]) == ("synthetic_provider", True, 7)
    assert set(row) == {"provider", "usage_day", "synthetic", "used", "updated_at"}  # 요청 내용·키·사용자 정보 없음


def test_quota_resets_at_kst_midnight_and_separates_providers(make):
    db = make().app.state.db
    now = [datetime(2026, 11, 29, 23, 59, tzinfo=KST)]
    a = DailyCallQuota(db, "provider_a", 1, synthetic=True, clock=lambda: now[0])
    b = DailyCallQuota(db, "provider_b", 1, synthetic=True, clock=lambda: now[0])
    a.acquire()
    b.acquire()
    with pytest.raises(QuotaExceeded):
        a.acquire()  # 재시도도 한 번으로 센다
    now[0] = datetime(2026, 11, 29, 15, 0, tzinfo=KST).replace(hour=0) + timedelta(days=1)  # 11-30 00:00 KST
    assert a.acquire() == 1
    with pytest.raises(QuotaExceeded):
        DailyCallQuota(db, "provider_c", 0).acquire()


def test_quota_store_failure_blocks_calls():
    class Broken:
        def connection(self):
            raise RuntimeError("db down")
    with pytest.raises(QuotaUnavailable):
        DailyCallQuota(Broken(), "provider_a", 10).acquire()


# ── 답변 피드백(FR-019) ────────────────────────────────────

def test_feedback_accepts_only_server_issued_ids_once(make, account, db_conn):
    client = make()
    signer = client.app.state.feedback
    message_id = signer.issue("settlement")
    r = client.post("/api/feedback", json={"messageId": message_id, "helpful": True}, headers=ORIGIN)
    assert r.status_code == 200 and r.json() == {"saved": True}
    again = client.post("/api/feedback", json={"messageId": message_id, "helpful": False}, headers=ORIGIN)
    assert again.status_code == 409 and again.json()["code"] == "ALREADY_SUBMITTED"
    forged = message_id[:-1] + ("0" if message_id[-1] != "0" else "1")
    for bad in (forged, "msg_abc", "anything", signer.issue("benefit").replace("msg_b", "msg_s")):
        assert client.post("/api/feedback", json={"messageId": bad, "helpful": True}, headers=ORIGIN).status_code == 400
    for body in ({"messageId": message_id}, {"messageId": message_id, "helpful": "yes"}, {"messageId": message_id, "helpful": True, "query": "x"}):
        assert client.post("/api/feedback", json=body, headers=ORIGIN).status_code == 400
    rows = db_conn.execute("SELECT * FROM answer_feedback").fetchall()
    assert len(rows) == 1 and set(rows[0]) == {"id", "message_id", "helpful", "created_at", "answer_kind"} and rows[0]["answer_kind"] == "settlement"


def test_feedback_stores_no_tracking_data(make, db_conn):
    client = make()
    client.cookies.set("mh_sid", "synthetic-session-cookie", path="/api")
    message_id = client.app.state.feedback.issue("image")
    client.post("/api/feedback", json={"messageId": message_id, "helpful": False}, headers=ORIGIN | {"X-Forwarded-For": "203.0.113.7"})
    dump = repr(db_conn.execute("SELECT * FROM answer_feedback").fetchall())
    assert "synthetic-session-cookie" not in dump and "203.0.113.7" not in dump and "testclient" not in dump


def test_feedback_from_another_process_key_is_rejected(make):
    a, b = make(), make()
    assert b.post("/api/feedback", json={"messageId": a.app.state.feedback.issue("other"), "helpful": True}, headers=ORIGIN).status_code == 400
    shared = make(feedback_signing_key="synthetic-signing-key-123456")
    again = make(feedback_signing_key="synthetic-signing-key-123456")
    assert again.post("/api/feedback", json={"messageId": shared.app.state.feedback.issue("other"), "helpful": True}, headers=ORIGIN).status_code == 200


def test_feedback_summary_is_aggregate_only(make, account):
    client = make()
    signer = client.app.state.feedback
    for kind, helpful in (("settlement", True), ("settlement", False), ("benefit", True), ("image", True)):
        client.post("/api/feedback", json={"messageId": signer.issue(kind), "helpful": helpful}, headers=ORIGIN)
    signed_in(client)
    body = client.get("/api/admin/feedback").json()
    assert body["helpful"] == 3 and body["notHelpful"] == 1
    assert {k["kind"]: (k["helpful"], k["notHelpful"]) for k in body["byKind"]} == {"benefit": (1, 0), "image": (1, 0), "settlement": (1, 1)}
    assert "msg_" not in str(body)


def test_feedback_unavailable_db_does_not_break_other_routes():
    client = TestClient(create_app(make_settings(database_url=None)))
    message_id = client.app.state.feedback.issue("other")
    assert client.post("/api/feedback", json={"messageId": message_id, "helpful": True}, headers=ORIGIN).status_code == 503
    assert client.get("/api/health/live").status_code == 200


# ── 색인 작업(FR-018, 2026-11-29) ─────────────────────────────
def test_benefit_index_job_creates_a_new_collection_and_keeps_existing(make, account, db_conn, tmp_path, monkeypatch):
    import chromadb

    from app import admin_jobs
    from app.embeddings import DIMENSION
    from tests.conftest import release_chroma
    from tests.test_benefit_rag import ITEMS
    from tests.fake_odcloud import KEY as ODCLOUD_KEY, FakeOdcloud
    from app.collectors.benefits import collect
    from app.collectors.odcloud import OdcloudClient
    from pydantic import SecretStr

    fake = FakeOdcloud()
    fake.fill(ITEMS)
    collect(db_conn, OdcloudClient(SecretStr(ODCLOUD_KEY), base_url=fake.url))
    fake.close()
    path = str(tmp_path / "chroma")
    client = chromadb.PersistentClient(path=path)
    client.create_collection("movehome_existing_keep", embedding_function=None).add(ids=["x"], embeddings=[[0.1] * DIMENSION])

    class FakeEmbedder:
        def __init__(self, *_a, **_k):
            pass

        def count(self, text, kind="passage"):
            return len(text.split())

        def embed_passages(self, texts):
            return [[1.0] + [0.0] * (DIMENSION - 1) for _ in texts]

    monkeypatch.setattr("app.embeddings.E5Embedder", FakeEmbedder)
    monkeypatch.setattr("app.vector_store.connect_chroma", lambda **_k: client)
    from tests.conftest import make_settings
    settings = make_settings(chroma_persist_dir=path)
    try:
        web = make({"benefits_index": lambda conn, trigger: admin_jobs.build_benefit_index(settings, conn, trigger)})
        headers = signed_in(web)
        job = wait_done(web, job_of(web, headers, "benefits_index").json()["jobId"], timeout=30)
        assert job["status"] == "succeeded" and job["processedCount"] > 0, job
        names = [c.name for c in client.list_collections()]
        assert "movehome_existing_keep" in names and client.get_collection("movehome_existing_keep").count() == 1
        assert any(n.startswith("movehome_benefits_") for n in names)
    finally:
        release_chroma()
