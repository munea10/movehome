"""PostgreSQL 실제 연결 테스트: 마이그레이션 재실행, 제약조건, Repository 읽기·쓰기, SQL Injection 방어.

테스트 DB의 임시 스키마에서만 실행하고 끝나면 그 스키마를 지운다(conftest.pg_schema).
"""
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors
from psycopg.rows import dict_row

from app.db import Database
from app.db.migrate import Migration, MigrationError, load_migrations, migrate
from app.main import create_app
from app.repositories import AdminAccountRepository, CollectionJobRepository, DistrictRepository, FeedbackRepository, JobConflict
from app.security import hash_password
from tests.conftest import make_settings

EXPECTED_TABLES = {
    "schema_migrations", "data_sources", "districts", "admin_dongs", "benefits", "rent_transactions", "rent_stats",
    "subway_stations", "waste_disposal_rules", "schools", "documents", "vector_indexes", "admin_accounts", "collection_jobs", "answer_feedback",
    "admin_sessions", "admin_login_failures", "collection_schedule_runs", "external_call_usage", "public_data_files",
    "apt_rent_transactions", "apt_rent_partitions", "apt_rent_stats", "apt_rent_stats_runs",
    "apt_rent_csv_files", "apt_rent_csv_transactions", "apt_rent_csv_relations", "apt_rent_csv_stats",
    "admin_dong_legal_dongs",
}
# 세션성 개인정보를 담는 테이블·컬럼이 없어야 한다(NFR-003).
FORBIDDEN_COLUMNS = {"work_location", "conditions", "query", "question", "answer_text", "image", "session_id", "ip_address", "user_agent"}


def tables(conn, schema):
    rows = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (schema,)).fetchall()
    return {r["table_name"] for r in rows}


def test_migrations_apply_once_and_rerun_is_noop(pg_schema):
    schema, url = pg_schema
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        assert migrate(conn) == [f"{n:04d}" for n in range(1, 17)]
        assert migrate(conn) == []
        assert migrate(conn) == []
        assert tables(conn, schema) == EXPECTED_TABLES
        assert conn.execute("SELECT count(*) AS n FROM districts").fetchone()["n"] == 16


def test_changed_migration_is_detected(db_conn):
    original = load_migrations()
    tampered = [Migration(m.version, m.name, m.sql + "\n-- changed") if m.version == "0002" else m for m in original]
    with pytest.raises(MigrationError):
        migrate(db_conn, tampered)


def test_new_migration_applies_incrementally(db_conn):
    extra = load_migrations() + [Migration("0999", "0999_test_only", "CREATE TABLE test_only_marker (id int);")]
    assert migrate(db_conn, extra) == ["0999"]
    assert migrate(db_conn, extra) == []


def test_migration_requires_autocommit(pg_schema):
    _, url = pg_schema
    with psycopg.connect(url) as conn, pytest.raises(MigrationError):
        migrate(conn)


def test_no_session_personal_data_columns(db_conn, pg_schema):
    schema, _ = pg_schema
    rows = db_conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s", (schema,)).fetchall()
    assert not ({r["column_name"] for r in rows} & FORBIDDEN_COLUMNS)


def test_districts_read_and_sql_injection_is_inert(db_conn):
    repo = DistrictRepository(db_conn)
    assert len(repo.list()) == 16
    assert repo.code_for("해운대구") == "26350"
    assert repo.code_for("중구' OR '1'='1") is None
    assert repo.code_for("x'; DROP TABLE districts; --") is None
    assert len(repo.list()) == 16


def test_feedback_write_read_and_duplicate(db_conn):
    repo = FeedbackRepository(db_conn)
    assert repo.save("msg_synthetic-1", True) is True
    assert repo.save("msg_synthetic-1", False) is False  # 첫 응답만 저장
    assert repo.get("msg_synthetic-1") is True
    with pytest.raises(pg_errors.CheckViolation):
        repo.save("bad id with spaces", True)


def test_collection_job_lifecycle_and_single_active_guard(db_conn):
    repo = CollectionJobRepository(db_conn)
    job = repo.create("benefits", "manual")
    assert job["status"] == "queued" and job["finished_at"] is None
    with pytest.raises(JobConflict):
        repo.create("benefits", "manual")
    other = repo.create("schools", "schedule")  # 다른 종류는 동시에 가능
    assert repo.mark_running(job["id"])["status"] == "running"
    done = repo.mark_succeeded(job["id"], 12, None)
    assert done["status"] == "succeeded" and done["processed_count"] == 12 and done["finished_at"] is not None
    assert repo.create("benefits", "manual")["status"] == "queued"  # 끝난 뒤에는 다시 실행 가능
    failed = repo.mark_failed(other["id"], "SOURCE_TIMEOUT", True)
    assert failed["kept_existing_data"] is True
    assert {r["dataset"] for r in repo.latest_per_dataset()} == {"benefits", "schools"}


def test_collection_job_state_constraint(db_conn):
    job = CollectionJobRepository(db_conn).create("rent", "manual")
    with pytest.raises(pg_errors.CheckViolation):
        db_conn.execute("UPDATE collection_jobs SET status = 'succeeded' WHERE id = %s", (job["id"],))
    with pytest.raises(pg_errors.CheckViolation):
        db_conn.execute("INSERT INTO collection_jobs (dataset, status, trigger) VALUES ('kakao', 'queued', 'manual')")


def test_admin_account_stores_hash_only(db_conn):
    repo = AdminAccountRepository(db_conn)
    repo.create("synthetic_admin", hash_password("synthetic-pass-123"))
    row = repo.get_by_username("synthetic_admin")
    assert row["password_hash"].startswith("scrypt$") and "synthetic-pass-123" not in row["password_hash"]
    with pytest.raises(pg_errors.CheckViolation):
        repo.create("plain_admin", "synthetic-pass-123")
    with pytest.raises(pg_errors.UniqueViolation):
        repo.create("synthetic_admin", hash_password("another-pass-456"))


def test_reference_constraints(db_conn):
    db_conn.execute(
        "INSERT INTO data_sources (id, name, agency, usage_terms) VALUES ('TEST-01', '합성 출처', '합성 기관', '테스트 전용')"
    )
    with pytest.raises(pg_errors.CheckViolation):
        db_conn.execute(
            """INSERT INTO benefits (id, title, agency, level, district_code, target, summary, content, apply_method, url, source_id)
               VALUES ('t1', '합성', '합성', 'city', '26350', '-', '-', '-', '-', 'https://example.org', 'TEST-01')"""
        )
    with pytest.raises(pg_errors.CheckViolation):
        db_conn.execute(
            """INSERT INTO benefits (id, title, agency, level, target, summary, content, apply_method, url, source_id)
               VALUES ('t2', '합성', '합성', 'city', '-', '-', '-', '-', 'javascript:alert(1)', 'TEST-01')"""
        )
    with pytest.raises(pg_errors.ForeignKeyViolation):
        db_conn.execute(
            """INSERT INTO subway_stations (id, name, line, lat, lng, source_id) VALUES ('s1', '합성역', '1호선', 35.1, 129.0, 'NOPE')"""
        )


def test_database_pool_and_health_with_real_db(pg_schema, tmp_path):
    _, url = pg_schema
    db = Database(url, min_size=1, max_size=2)
    db.open()
    try:
        assert db.ping() is True
        with db.connection() as conn:
            assert conn.execute("SELECT 41 + 1 AS n").fetchone()["n"] == 42
    finally:
        db.close()

    settings = make_settings(database_url=url, chroma_persist_dir=str(tmp_path / "chroma"))
    with TestClient(create_app(settings)) as c:
        unmigrated = c.get("/api/health")
    assert unmigrated.status_code == 503 and unmigrated.json()["schema"] == "missing"  # 마이그레이션 미적용 DB는 준비 안 됨
    with psycopg.connect(url, autocommit=True) as conn:
        migrate(conn)
    with TestClient(create_app(settings)) as c:
        r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok", "vectorStore": "ok", "schema": "ok"}
