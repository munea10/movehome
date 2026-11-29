"""시험 출력의 DB 비밀번호 비노출(재발 방지). 실제 DB·비밀번호를 쓰지 않는다(닫힌 포트와 합성 비밀번호).

사고: DB가 꺼진 상태에서 pg_schema 픽스처 준비가 실패하자 pytest 추적이 함수 인자(접속 문자열 전체)를 출력했다.
Codex 재현(1차): 이스케이프된 따옴표 딕셔너리 값, 공백 든 따옴표 값, --log-cli-level 실시간 로그, -s 출력.
Codex 재현(2차): URL 쿼리 password 미이전·하위 프로세스 상속·tee-sys 차단 우회, 버퍼 경계·flush 분할 출력, 로그 extra 필드, 중첩 repr.
방침: 실제 비밀값이 설정된 실행에서는 가림을 보장할 수 없는 출력 옵션을 막고(종료 코드 4), 기본 캡처 경로만 지원한다.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus

import pytest

from tests import secret_guard
from tests.conftest import RedactedDsn, redact_dsn

# 합성 비밀번호: 공백·홑따옴표·겹따옴표·역슬래시·@·%·콜론·& 포함
FAKE = "Fk p@ss 'q\"\\x%:7c1&-synthetic"
TESTS = Path(__file__).resolve().parent


def _variants(value: str) -> set[str]:
    return {value, repr(value)[1:-1], json.dumps(value)[1:-1], quote(value, safe=""), quote_plus(value), repr(repr(value))[1:-1],
            value.replace("\\", "\\\\"), quote(quote(value, safe=""), safe=""), repr(repr(repr(value)))[1:-1]}


def _leaks(text: str) -> list[str]:
    found = [v for v in _variants(FAKE) if v in text]
    return found + [p for p in ("Fk p@ss", "7c1&-synthetic", "7c1%26-synthetic") if p in text]


# ── 가림 규칙 ──────────────────────────────────────────────

def test_pattern_redaction_handles_quotes_spaces_escapes_and_nested_repr():
    plain = "Xy z\\'w\" v@1"  # 등록하지 않은 값: 형태 규칙만으로 가려야 한다
    cases = [
        "{'password': 'Xy z\\'w\" v@1', 'host': 'h'}",
        '{"password": "Xy z\'w\\" v@1"}',
        "user=u password='Xy z\\'w v@1' host=h",
        'user=u password="Xy z w@1" host=h',
        "PGPASSWORD=Xyzw-v@1 next",
        f"postgresql://u:{quote(plain, safe='')}@127.0.0.1:1/db",
        "postgres://u:Xy\\@z@h/d",
        repr(repr({"password": plain, "host": "h"})),  # 중첩 repr: \'password\': \'…\'
        repr(str({"user": "u", "password": plain})),
        json.dumps(json.dumps({"password": plain})),
        f"postgresql://u@h/d?connect_timeout=2&password={quote(plain, safe='')}",  # 쿼리 비밀번호
    ]
    for text in cases:
        out = redact_dsn(text)
        assert "Xy z" not in out and "Xyzw" not in out and "v@1" not in out and "v%401" not in out and "***" in out, (text, out)
    assert redact_dsn("postgresql://u@h/d") == "postgresql://u@h/d"
    assert redact_dsn("{'host': 'h', 'port': 5432}") == "{'host': 'h', 'port': 5432}"


def test_known_secret_variants_are_removed_including_triple_nesting():
    secret_guard.register(FAKE)
    for variant in _variants(FAKE):
        out = redact_dsn(f"noise <{variant}> noise")
        assert not _leaks(out) and "noise" in out, variant


def test_redacted_dsn_keeps_value_but_hides_repr():
    dsn = RedactedDsn(f"postgresql://u:{quote(FAKE, safe='')}@127.0.0.1:1/db")
    assert quote(FAKE, safe="") in str(dsn) and quote(FAKE, safe="") not in repr(dsn) and "***" in repr(("schema", dsn))


# ── 접속 설정(libpq 해석 기준) ──────────────────────────────────

def _passfile_line(passfile: str) -> str:
    return Path(passfile).read_text(encoding="utf-8").splitlines()[0]


@pytest.mark.parametrize("url", [
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1:5432/t?connect_timeout=2",
    f"postgresql://movehome@127.0.0.1:5432/t?connect_timeout=2&password={quote(FAKE, safe='')}",  # 쿼리 비밀번호(Codex 재현)
    f"postgresql://movehome@127.0.0.1:5432/t?password={quote(FAKE, safe='')}&connect_timeout=2",  # libpq는 '+'를 공백으로 풀지 않는다
])
def test_password_moves_to_passfile_from_userinfo_or_query(tmp_path, url):
    clean, passfile = secret_guard.strip_password(url, tmp_path)
    assert clean == "postgresql://movehome@127.0.0.1:5432/t?connect_timeout=2" and not _leaks(clean)
    line = _passfile_line(passfile)
    assert line.startswith("127.0.0.1:5432:*:movehome:") and line.endswith(FAKE.replace("\\", "\\\\").replace(":", "\\:"))


def test_pgpassword_moves_to_passfile_and_conflicts_are_refused(tmp_path):
    clean, passfile = secret_guard.strip_password("postgresql://movehome@127.0.0.1:5432/t", tmp_path, pgpassword=FAKE)
    assert "password" not in clean and _passfile_line(passfile).endswith(FAKE.replace("\\", "\\\\").replace(":", "\\:"))
    with pytest.raises(secret_guard.UnsupportedDsn) as err:
        secret_guard.strip_password(f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t", tmp_path, pgpassword="other-value-1")
    assert not _leaks(str(err.value))


@pytest.mark.parametrize("url", [
    f"host=127.0.0.1 user=movehome password='{FAKE}' dbname=t",  # 키=값 형식
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?password={quote(FAKE, safe='')}",  # 두 곳에 비밀번호
    f"postgresql://movehome@127.0.0.1/t?password={quote(FAKE, safe='')}&password=x",  # 중복
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?hostaddr=10.0.0.5",
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?host=10.0.0.5",
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?passfile=x",
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?service=x",
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?options=-csearch_path%3Dx",
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1,10.0.0.5/t",  # 여러 호스트
    f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1/t?dbname=other",
])
def test_unsupported_or_contradictory_settings_are_refused_without_values(tmp_path, url):
    with pytest.raises(secret_guard.UnsupportedDsn) as err:
        secret_guard.strip_password(url, tmp_path)
    assert not _leaks(str(err.value)) and "127.0.0.1" not in str(err.value) and not list(tmp_path.iterdir())


# ── PGPASSFILE 보호 ──────────────────────────────────────────

def test_passfile_dir_creation_permission_error_is_not_retried(tmp_path, monkeypatch):
    original_mkdir = os.mkdir
    calls = []

    def deny_run_dir(path, mode=0o777):
        candidate = Path(path)
        if candidate.parent != tmp_path or not candidate.name.startswith("run-"):
            return original_mkdir(path, mode)
        calls.append(candidate)
        assert len(calls) == 1  # 이전 구현의 Windows 재시도 중에도 시험이 멈추지 않도록 한다.
        raise PermissionError("synthetic access denied")

    monkeypatch.setattr(os, "mkdir", deny_run_dir)
    with pytest.raises(PermissionError, match="synthetic access denied"):
        secret_guard.make_passfile_dir(tmp_path)
    assert len(calls) == 1 and not list(tmp_path.iterdir())


def test_passfile_dir_is_per_run_and_stale_dirs_of_dead_runs_are_swept(tmp_path):
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    dead_pid = int(done.stdout.strip())
    stale = tmp_path / f"run-{dead_pid}-abc123"
    stale.mkdir()
    (stale / "pgpass.conf").write_text("x", encoding="utf-8")
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        running = tmp_path / f"run-{alive.pid}-def456"  # 실행 중인 다른 시험의 파일
        running.mkdir()
        (running / "pgpass.conf").write_text("x", encoding="utf-8")
        other = tmp_path / "unrelated"
        other.mkdir()
        made = secret_guard.make_passfile_dir(tmp_path)
        assert made.parent == tmp_path and made.name.startswith(f"run-{os.getpid()}-")
        assert not stale.exists() and running.exists() and other.exists()
    finally:
        alive.kill()
        alive.wait()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL 확인")
def test_default_passfile_dir_acl_has_no_broad_groups():
    made = secret_guard.make_passfile_dir()
    try:
        sddl = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Acl -LiteralPath '{made}').Sddl"],
                              capture_output=True, text=True, timeout=60).stdout
        assert sddl.startswith("O:")
        for sid in (";;;WD)", ";;;AU)", ";;;BU)", ";;;S-1-1-0)", ";;;S-1-5-11)", ";;;S-1-5-32-545)", ";;;BG)"):
            assert sid not in sddl, sid  # Everyone·Authenticated Users·Users·Guests 허용 없음
    finally:
        shutil.rmtree(made, ignore_errors=True)


# ── 실제 pytest 실행(합성 비밀번호, 닫힌 포트) ──────────────────────

PROBE = r'''
import logging
import os
import sys
from urllib.parse import quote
SECRET = {secret!r}

def test_needs_db(pg_schema):
    assert pg_schema

def test_env_has_no_secret_for_subprocesses():
    assert "PGPASSWORD" not in os.environ and "DATABASE_URL" not in os.environ
    assert not any(SECRET in v or quote(SECRET, safe="") in v for v in os.environ.values())
    assert os.environ.get("PGPASSFILE") and "password" not in os.environ["TEST_DATABASE_URL"]

def test_prints_and_logs(test_database_url):
    print("dsn", test_database_url)
    print("raw", SECRET, repr({{"password": SECRET}}), repr(repr({{"password": SECRET}})), quote(quote(SECRET, safe=""), safe=""))
    print("x" * 9000 + SECRET + "y" * 100)  # 긴 줄
    sys.stdout.write(SECRET[:6]); sys.stdout.flush(); sys.stdout.write(SECRET[6:] + "\n")  # 쓰기 사이 flush
    log = logging.getLogger("probe")
    log.warning("connect failed for %s with %r", test_database_url, {{"password": SECRET}})
    log.warning("extra field", extra={{"conninfo": {{"user": "movehome", "password": SECRET}}, "raw": SECRET}})
    try:
        raise ValueError("bad " + repr(SECRET))
    except ValueError:
        log.exception("wrapped")
    local_conninfo = {{"user": "movehome", "password": SECRET, "host": "127.0.0.1"}}
    raise AssertionError("connect failed: " + SECRET + " / " + str(local_conninfo))
'''

URLS = {
    "userinfo": f"postgresql://movehome:{quote(FAKE, safe='')}@127.0.0.1:1/movehome_test?connect_timeout=2",
    "query": f"postgresql://movehome@127.0.0.1:1/movehome_test?connect_timeout=2&password={quote(FAKE, safe='')}",
    "pgpassword": "postgresql://movehome@127.0.0.1:1/movehome_test?connect_timeout=2",
}


def _run_probe(*options: str, url: str = "userinfo", extra_env: dict | None = None):
    probe_dir = TESTS / f"_probe_{os.getpid()}"
    probe_dir.mkdir(exist_ok=True)
    (probe_dir / "test_probe.py").write_text(PROBE.format(secret=FAKE), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("REQUIRE_DB_TESTS", "PGPASSFILE", "PYTEST_ADDOPTS")}
    env |= {"TEST_DATABASE_URL": URLS[url], "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    if url == "pgpassword":
        env["PGPASSWORD"] = FAKE
    env |= extra_env or {}
    args = [sys.executable, "-m", "pytest", str(probe_dir), "-p", "no:cacheprovider", *options]
    run = subprocess.run(args, cwd=TESTS.parent, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return run.returncode, run.stdout + run.stderr


@pytest.mark.parametrize("url", sorted(URLS))
def test_default_capture_outputs_never_contain_password(tmp_path, url):
    try:
        for options in ([], ["-rA", "--tb=long", "-o", "log_format=%(levelname)s %(message)s %(conninfo)s %(raw)s"], ["-v", "--tb=short"]):
            xml = tmp_path / f"junit{len(options)}.xml"
            code, output = _run_probe(*options, f"--junitxml={xml}", url=url)
            report = xml.read_text(encoding="utf-8") if xml.exists() else ""
            assert code == 1 and "1 failed" in output and "1 passed" in output and "1 error" in output, (url, options, output[-600:])
            for text in (output, report):
                assert not _leaks(text), (url, options, _leaks(text))
            assert "***" in output and "127.0.0.1" in output and "connect failed" in output, (url, options)  # 진단 정보 유지
    finally:
        shutil.rmtree(TESTS / f"_probe_{os.getpid()}", ignore_errors=True)


BLOCKED = [
    (["-s"], None), (["--capture=no"], None), (["--capture=tee-sys"], None),
    (["--log-cli-level=DEBUG"], None), (["-o", "log_cli=true"], None), (["--log-file=probe.log"], None),
    (["--pdb"], None), (["--trace"], None), (["--showlocals"], None), (["-l"], None),
    ([], {"PYTEST_ADDOPTS": "-s"}), ([], {"PYTEST_ADDOPTS": "--capture=tee-sys"}), ([], {"PYTEST_ADDOPTS": "-o log_cli=true"}),
    ([], {"PYTEST_ADDOPTS": "--showlocals"}),
]


@pytest.mark.parametrize("url", ["userinfo", "query", "pgpassword"])
def test_unsafe_output_options_are_refused(url, tmp_path):
    try:
        for options, extra in BLOCKED + [(["--debug", str(tmp_path / "debug.log")], None)]:
            code, output = _run_probe(*options, url=url, extra_env=extra)
            assert code == 4 and "쓸 수 없습니다" in output and not _leaks(output), (url, options, extra, output[-400:])
        debug = tmp_path / "debug.log"
        assert not debug.exists() or not _leaks(debug.read_text(encoding="utf-8", errors="replace"))
        assert not (TESTS.parent / "probe.log").exists()
    finally:
        shutil.rmtree(TESTS / f"_probe_{os.getpid()}", ignore_errors=True)


def test_unsupported_libpq_env_and_settings_are_refused_before_connecting():
    try:
        for url, extra in (("userinfo", {"PGSERVICE": "x"}), ("userinfo", {"PGHOSTADDR": "10.0.0.5"}),
                           ("userinfo", {"TEST_DATABASE_URL": f"host=127.0.0.1 password='{FAKE}' dbname=t user=u"}),
                           ("userinfo", {"TEST_DATABASE_URL": URLS["userinfo"] + f"&password={quote(FAKE, safe='')}"})):
            code, output = _run_probe(url=url, extra_env=extra)
            assert code == 4 and not _leaks(output), (extra.keys(), output[-400:])
    finally:
        shutil.rmtree(TESTS / f"_probe_{os.getpid()}", ignore_errors=True)
