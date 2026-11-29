"""테스트 공통 설정. 모든 테스트 데이터는 합성 값이며 실제 사용자 정보가 아니다.

- API 테스트는 DB·ChromaDB 없이 실행된다(가짜 시계로 세션 만료 확인).
- DB 테스트는 TEST_DATABASE_URL(환경변수 또는 backend/.env)의 테스트 DB에 임시 스키마를 만들어 쓰고 끝나면 그 스키마만 지운다.
  개발 DB(DATABASE_URL)는 건드리지 않는다. 설정이 없으면 건너뛰고, REQUIRE_DB_TESTS=1이면 실패로 처리한다(CI).
- 접속 문자열의 비밀번호를 시험 출력에 남기지 않는다: 픽스처 값의 repr을 가리고(RedactedDsn), 실패 보고서·캡처 출력 전체에서
  URL('postgresql://사용자:비밀번호@'), libpq 키=값('password=…'), 딕셔너리('password': '…') 표기의 비밀번호를 '***'로 바꾼다
  (DB 연결 실패 추적에 인자로 찍혀 노출된 사고의 재발 방지).
"""
import os
import re
import secrets
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.config import Settings
from app.main import create_app
from app.sessions import SessionStore

ALLOWED_ORIGIN = "http://localhost:5173"

# postgres://user:password@ / postgresql://user:password@ 의 password 부분(따옴표·공백 전까지)
_DSN_SECRET = re.compile(r"(?i)\b(postgres(?:ql)?(?:\+\w+)?://[^:/@\s'\"]+:)[^@\s'\"]*@")


# libpq 키=값 형식(psycopg가 내부에서 만드는 conninfo: "user=… password=… host=…")과 PGPASSWORD 환경변수 표기
_KV_SECRET = re.compile(r"(?i)\b((?:pg)?password\s*=\s*)('(?:[^'\\]|\\.)*'|[^\s'\"]+)")


# 딕셔너리 표기(--showlocals 등으로 psycopg 내부 변수가 찍힐 때): 'password': '…'
_DICT_SECRET = re.compile(r"""(?i)(['"](?:pg)?password['"]\s*:\s*)(['"])(?:(?!\2).)*\2""")


def redact_dsn(text: str) -> str:
    text = _DSN_SECRET.sub(r"\1***@", text)
    text = _DICT_SECRET.sub(r"\1\2***\2", text)
    return _KV_SECRET.sub(r"\1***", text)


class RedactedDsn(str):
    """연결 문자열. 실제 값(str)은 그대로 쓰고, 표시(repr)만 비밀번호를 가린다(실패 추적의 인자 표시에 대비)."""

    def __repr__(self) -> str:
        return repr(redact_dsn(str.__str__(self)))


def _redact_report(report) -> None:
    if report.longrepr is not None:
        text = str(report.longrepr)
        clean = redact_dsn(text)
        if clean != text:
            report.longrepr = clean
    report.sections = [(title, redact_dsn(body)) for title, body in report.sections]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    _redact_report(outcome.get_result())


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    outcome = yield
    _redact_report(outcome.get_result())


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_settings(**overrides) -> Settings:
    values = {"app_env": "test", "database_url": None, "chroma_host": None, "chroma_persist_dir": None, "cors_origins": ALLOWED_ORIGIN}
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(clock: FakeClock) -> SessionStore:
    return SessionStore(30 * 60, clock=clock)


@pytest.fixture
def client(store: SessionStore):
    app = create_app(make_settings(), sessions=store)
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def _env_value(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    env = Path(__file__).resolve().parents[1] / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip() or None
    return None


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = _env_value("TEST_DATABASE_URL")
    if not url:
        if os.environ.get("REQUIRE_DB_TESTS") == "1":
            pytest.fail("REQUIRE_DB_TESTS=1인데 TEST_DATABASE_URL이 없습니다.")
        pytest.skip("TEST_DATABASE_URL이 없어 PostgreSQL 테스트를 건너뜁니다.")
    return RedactedDsn(url)


@pytest.fixture
def pg_schema(test_database_url: str):
    """테스트 전용 임시 스키마 이름과 그 스키마를 기본 검색 경로로 쓰는 연결 문자열."""
    name = f"t_{secrets.token_hex(6)}"
    with psycopg.connect(test_database_url, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{name}"')
    try:
        yield name, RedactedDsn(f"{test_database_url}{'&' if '?' in test_database_url else '?'}options=-csearch_path%3D{name}")
    finally:
        with psycopg.connect(test_database_url, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture
def db_conn(pg_schema):
    from app.db.migrate import migrate

    _, url = pg_schema
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        migrate(conn)
        yield conn


def release_chroma() -> None:
    """내장 ChromaDB는 경로마다 프로세스 전역 클라이언트(SQLite·HNSW writer)를 캐시에 둔다. 테스트마다 새 임시 경로를 쓰므로
    끝날 때 캐시를 비워 writer·파일 핸들이 다음 테스트까지 남지 않게 한다(D-1: HNSW writer 오류 조사)."""
    import gc

    from chromadb.api.shared_system_client import SharedSystemClient
    SharedSystemClient.clear_system_cache()
    gc.collect()
