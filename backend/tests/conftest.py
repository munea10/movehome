"""테스트 공통 설정. 모든 테스트 데이터는 합성 값이며 실제 사용자 정보가 아니다.

- API 테스트는 DB·ChromaDB 없이 실행된다(가짜 시계로 세션 만료 확인).
- DB 테스트는 TEST_DATABASE_URL(환경변수 또는 backend/.env)의 테스트 DB에 임시 스키마를 만들어 쓰고 끝나면 그 스키마만 지운다.
  개발 DB(DATABASE_URL)는 건드리지 않는다. 설정이 없으면 건너뛰고, REQUIRE_DB_TESTS=1이면 실패로 처리한다(CI).
- DB 비밀번호를 시험 출력에 남기지 않는다(tests/secret_guard.py). 시작할 때 테스트 DB 접속 설정을 libpq 해석 기준으로 검사해
  비밀번호(URL·쿼리·PGPASSWORD)를 실행별 임시 PGPASSFILE로만 넘기고, 하위 프로세스에 물려줄 환경변수에서 비밀값을 뺀다.
  실제 비밀값이 설정된 실행에서는 가림을 보장할 수 없는 출력 옵션(-s, tee-sys, 실시간 로그, 로그 파일, --pdb, --trace,
  --showlocals, --debug)을 명령행·PYTEST_ADDOPTS·설정 파일 어느 쪽으로 켜도 사용 오류(종료 코드 4)로 막는다.
  기본 캡처의 보고서·캡처·로그·JUnit에서 알려진 비밀값과 표기를 지운다. pytest 밖 스크립트는 보호하지 않는다.
"""
import os
import secrets
from pathlib import Path

import psycopg
import pytest
from tests.session_client import SessionTestClient as TestClient
from psycopg.rows import dict_row

from app.config import Settings
from app.main import create_app
from app.sessions import SessionStore
from tests import secret_guard

ALLOWED_ORIGIN = "http://localhost:5173"

_guard = {"dsn": None, "dir": None}

# 하위 프로세스에 물려주지 않을 비밀값 환경변수(값은 가림 대상으로 등록만 한다). 테스트는 make_settings(_env_file=None)로 설정을 직접 만든다.
_SECRET_ENV = ("DATABASE_URL", "PGPASSWORD", "GROQ_API_KEY", "KAKAO_REST_API_KEY", "NEIS_API_KEY", "DATA_GO_KR_SERVICE_KEY",
               "FEEDBACK_SIGNING_KEY")
# 접속 대상·비밀번호를 바꿀 수 있어 지원하지 않는 libpq 환경변수
_UNSUPPORTED_PG_ENV = ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS")


def redact_dsn(text: str) -> str:
    return secret_guard.redact(text)


class RedactedDsn(str):
    """연결 문자열. 실제 값(str)은 그대로 쓰고, 표시(repr)는 가린다(비밀번호는 이미 PGPASSFILE로 옮겨 값에도 없다)."""

    def __repr__(self) -> str:
        return repr(redact_dsn(str.__str__(self)))


def _unsafe_options(config) -> list[str]:
    """기본 캡처를 거치지 않고 출력하거나 지역 변수·대화형 디버거를 여는 옵션. 명령행·PYTEST_ADDOPTS·설정 파일 결과를 모두 본다."""
    opt = config.option
    checks = (
        ("-s/--capture=no", opt.capture == "no"),
        ("--capture=tee-sys", opt.capture == "tee-sys"),
        ("--log-cli-level/log_cli(실시간 로그)", bool(config.getoption("log_cli_level", None)) or bool(config.getini("log_cli"))),
        ("--log-file/log_file(로그 파일)", bool(config.getoption("log_file", None)) or bool(config.getini("log_file"))),
        ("--pdb", bool(opt.usepdb)),
        ("--trace", bool(getattr(opt, "trace", False))),
        ("--showlocals/-l", bool(getattr(opt, "showlocals", False))),
        ("--debug", bool(getattr(opt, "debug", None))),
    )
    return [name for name, on in checks if on]


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """가장 먼저: 비밀값 등록 → 위험 옵션 차단 → 테스트 DB 비밀번호를 PGPASSFILE로 이전 → 하위 프로세스 환경에서 비밀값 제거."""
    for name in _SECRET_ENV:
        value = _env_value(name)
        secret_guard.register(secret_guard.dsn_password(value) if name == "DATABASE_URL" else value)
    url = _env_value("TEST_DATABASE_URL")
    pgpassword = os.environ.get("PGPASSWORD") or None
    if url:
        secret_guard.register(secret_guard.dsn_password(url))
    if secret_guard.active() or url:
        unsafe = _unsafe_options(config)
        if unsafe:
            raise pytest.UsageError(f"실제 DB 비밀번호·키가 설정된 실행에서는 {', '.join(unsafe)}를 쓸 수 없습니다(비밀번호 노출 방지, 가림 미보장). "
                                    "기본 캡처로 실행해 주세요(실패 보고서·캡처 출력·-rA·JUnit은 가린 상태로 나옵니다).")
        bad_env = [n for n in _UNSUPPORTED_PG_ENV if os.environ.get(n)]
        if bad_env:
            raise pytest.UsageError(f"지원하지 않는 libpq 환경변수가 설정돼 있습니다: {', '.join(bad_env)}(값은 표시하지 않음)")
    if url:
        try:
            _guard["dir"] = secret_guard.make_passfile_dir()
            clean, passfile = secret_guard.strip_password(url, _guard["dir"], pgpassword)
        except secret_guard.UnsupportedDsn as exc:
            raise pytest.UsageError(f"TEST_DATABASE_URL을 쓸 수 없습니다: {exc}(값은 표시하지 않음).") from None
        except Exception as exc:  # noqa: BLE001 - 원문에 값이 섞일 수 있어 종류만
            raise pytest.UsageError(f"TEST_DATABASE_URL 준비 실패({type(exc).__name__}, 값은 표시하지 않음).") from None
        del url
        if passfile:
            os.environ["PGPASSFILE"] = passfile
        os.environ["TEST_DATABASE_URL"] = clean  # 하위 프로세스·다시 읽기에도 비밀번호 없는 값
        _guard["dsn"] = clean
    for name in _SECRET_ENV:
        os.environ.pop(name, None)  # 하위 프로세스에 비밀값을 물려주지 않는다(PGPASSWORD는 PGPASSFILE로 이전됨)
    secret_guard.install_logging()


def pytest_sessionstart(session):
    plugin = session.config.pluginmanager.get_plugin("logging-plugin")
    for attr in ("log_cli_handler", "log_file_handler", "caplog_handler", "report_handler"):
        handler = getattr(plugin, attr, None) if plugin else None
        if handler is not None:
            handler.addFilter(secret_guard.RedactFilter())


def pytest_unconfigure(config):
    import shutil
    secret_guard.uninstall_logging()
    if _guard["dir"]:
        shutil.rmtree(_guard["dir"], ignore_errors=True)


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
    url = _guard["dsn"] or _env_value("TEST_DATABASE_URL")  # 비밀번호는 PGPASSFILE에만 있다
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
