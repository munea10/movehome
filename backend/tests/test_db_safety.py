"""DB 구조 확인(마이그레이션 미적용 DB의 명확한 안내, 2026-11-29). 테스트 DB 임시 스키마만 쓴다."""
import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.db.migrate import Migration, load_migrations, migrate, schema_status
from app.main import create_app
from tests.conftest import make_settings


def test_schema_status_states(pg_schema):
    _, url = pg_schema
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        assert schema_status(conn)["status"] == "missing"
        migrate(conn)
        state = schema_status(conn)
        assert state["status"] == "ok" and state["applied"] == state["expected"] == load_migrations()[-1].version
        extra = load_migrations() + [Migration("9999", "9999_future", "SELECT 1;")]
        assert schema_status(conn, extra) == {"status": "outdated", "applied": state["applied"], "expected": "9999", "pending": ["9999"]}
        changed = load_migrations()
        changed[0] = Migration(changed[0].version, changed[0].name, changed[0].sql + "\n-- changed")
        assert schema_status(conn, changed)["status"] == "mismatch"


def test_unmigrated_database_gets_a_clear_error_and_degraded_health(pg_schema):
    _, url = pg_schema
    with TestClient(create_app(make_settings(database_url=url))) as client:
        sources = client.get("/api/data-sources")
        health = client.get("/api/health")
    assert sources.status_code == 503 and sources.json()["code"] == "SCHEMA_OUTDATED" and "schema_migrations" not in sources.text
    assert health.status_code == 503 and health.json()["schema"] == "missing"


def test_migrated_database_reports_schema_ok(db_conn, pg_schema):
    with TestClient(create_app(make_settings(database_url=pg_schema[1]))) as client:
        body = client.get("/api/health").json()
    assert body["schema"] == "ok" and body["database"] == "ok"
