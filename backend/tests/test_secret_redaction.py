"""시험 출력의 DB 비밀번호 비노출(재발 방지). 실제 DB·비밀번호를 쓰지 않는다(닫힌 포트와 합성 비밀번호).

사고: DB가 꺼진 상태에서 pg_schema 픽스처 준비가 실패하자 pytest 추적이 함수 인자(접속 문자열 전체)를 출력했다.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests.conftest import RedactedDsn, redact_dsn

FAKE = "FakeProbe-NotARealSecret-7c1"
TESTS = Path(__file__).resolve().parent


def test_redact_dsn_variants():
    for dsn in (f"postgresql://movehome:{FAKE}@127.0.0.1:5432/db", f"postgres://u:{FAKE}@h/d?x=1", f"postgresql+psycopg://u:{FAKE}@h/d"):
        assert FAKE not in redact_dsn(dsn) and "***@" in redact_dsn(dsn)
    assert redact_dsn("postgresql://u@h/d") == "postgresql://u@h/d"  # 비밀번호 없는 주소는 그대로
    # psycopg 내부 conninfo(키=값)와 환경변수 표기
    for kv in (f"user=u password={FAKE} host=h", f"user=u password='{FAKE} x' host=h", f"PGPASSWORD={FAKE}",
               f"{{'user': 'u', 'password': '{FAKE}', 'host': 'h'}}", f'{{"password": "{FAKE}"}}'):
        assert FAKE not in redact_dsn(kv) and "***" in redact_dsn(kv)


def test_redacted_dsn_keeps_value_but_hides_repr():
    dsn = RedactedDsn(f"postgresql://u:{FAKE}@127.0.0.1:1/db")
    assert FAKE in dsn and FAKE in f"{dsn}" and FAKE not in repr(dsn) and FAKE not in repr(("schema", dsn))


def test_db_connection_failure_output_has_no_password():
    probe_dir = TESTS / f"_probe_{os.getpid()}"
    probe_dir.mkdir()
    try:
        (probe_dir / "test_probe.py").write_text(
            "def test_needs_db(pg_schema):\n    assert pg_schema\n\n"
            "def test_fails_with_dsn_in_message(test_database_url):\n    raise AssertionError(f'connect failed: {str(test_database_url)}')\n",
            encoding="utf-8",
        )
        env = os.environ | {"TEST_DATABASE_URL": f"postgresql://movehome:{FAKE}@127.0.0.1:1/movehome_test?connect_timeout=2",
                            "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("REQUIRE_DB_TESTS", None)
        for options in ([], ["--showlocals", "--tb=long", "-rA"]):
            run = subprocess.run(
                [sys.executable, "-m", "pytest", str(probe_dir), "-p", "no:cacheprovider", *options],
                cwd=TESTS.parent, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
            output = run.stdout + run.stderr
            assert run.returncode != 0 and ("2 error" in output or "error" in output.lower())  # 실제로 실패했는지
            assert FAKE not in output, options
            assert "***@127.0.0.1:1" in output  # 가린 형태로는 남아 원인 파악은 가능
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
