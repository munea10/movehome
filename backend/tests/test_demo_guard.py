"""시연 실행 가드(scripts/demo.py). 합성 설정·합성 비밀번호만 쓰고 실제 DB·원격 서버에 연결하지 않는다.

Codex 재현: 환경변수로 DATABASE_URL·CHROMA_* 등을 덮어쓰면 사전 확인은 .env.demo, 서버는 환경변수 값을 써서 다른 DB·원격 호스트에 붙을 수 있었다.
수정: 설정은 .env.demo 파일만으로 한 번 확정(환경변수 미반영), 덮어쓰기·PG* 환경변수는 거부, 그 설정 객체로 확인·연결·서버 시작.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

BACKEND = Path(__file__).resolve().parents[1]
FAKE = "Dm p@ss 'q\"\\x%:9z-synthetic"
GOOD_URL = f"postgresql://movehome_demo:{quote(FAKE, safe='')}@127.0.0.1:5432/movehome_demo?connect_timeout=5"
GOOD = {"APP_ENV": "development", "DATABASE_URL": GOOD_URL, "CHROMA_HOST": "", "CHROMA_PERSIST_DIR": "", "BENEFIT_COLLECTION": "",
        "GROQ_API_KEY": "", "IMAGE_ANALYSIS_ENABLED": "false", "KAKAO_LOCAL_ENABLED": "false", "KAKAO_REST_API_KEY": "",
        "ADMIN_ENABLED": "false", "SCHEDULER_ENABLED": "false", "RENT_CSV_INTERNAL_ENABLED": "true"}


@pytest.fixture(scope="module")
def demo():
    spec = importlib.util.spec_from_file_location("demo_script", BACKEND / "scripts" / "demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env_file(tmp_path: Path, **changes) -> Path:
    values = GOOD | changes
    path = tmp_path / ".env.demo"
    path.write_text("\n".join(f"{k}={v}" for k, v in values.items()) + "\n", encoding="utf-8")
    return path


def _no_leak(text: str) -> bool:
    return FAKE not in text and quote(FAKE, safe="") not in text and "Dm p@ss" not in text


def test_good_demo_settings_are_accepted(demo, tmp_path):
    s = demo.demo_settings(_env_file(tmp_path), environ={})
    assert s.database_url.get_secret_value() == GOOD_URL and s.rent_csv_internal_enabled and not s.chroma_host


def test_environment_never_feeds_the_settings(demo, tmp_path, monkeypatch):
    """덮어쓰기 검사를 건너뛰어도(environ={}) 실제 프로세스 환경변수는 설정에 반영되지 않는다."""
    monkeypatch.setenv("DATABASE_URL", f"postgresql://movehome:{quote(FAKE, safe='')}@10.0.0.5:5432/movehome")
    monkeypatch.setenv("CHROMA_HOST", "10.0.0.6")
    monkeypatch.setenv("CHROMA_PERSIST_DIR", "C:/movehome/chroma")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_synthetic_key_0000")
    monkeypatch.setenv("IMAGE_ANALYSIS_ENABLED", "true")
    s = demo.demo_settings(_env_file(tmp_path), environ={})
    assert s.database_url.get_secret_value() == GOOD_URL and not s.chroma_host and not s.chroma_persist_dir
    assert s.groq_api_key is None and not s.image_analysis_enabled


def test_dotenv_variable_reference_is_refused_without_expansion(demo, tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_DEMO_URL", GOOD_URL)
    with pytest.raises(demo.Abort, match="변수 참조") as err:
        demo.demo_settings(_env_file(tmp_path, DATABASE_URL="${AUDIT_DEMO_URL}"), environ={"AUDIT_DEMO_URL": GOOD_URL})
    assert _no_leak(str(err.value)) and "AUDIT_DEMO_URL" not in str(err.value)


def test_environment_overrides_are_refused_by_name(demo, tmp_path):
    environ = {"DATABASE_URL": GOOD_URL.replace("movehome_demo?", "movehome?"), "chroma_host": "10.0.0.6", "CHROMA_PERSIST_DIR": "x",
               "GROQ_API_KEY": "k", "KAKAO_REST_API_KEY": "k", "IMAGE_ANALYSIS_ENABLED": "true", "MOVEHOME_ENV_FILE": ".env",
               "PGHOST": "10.0.0.5", "PGHOSTADDR": "10.0.0.5", "PGPORT": "6543", "PGPASSWORD": FAKE, "PGSERVICE": "x", "PGOPTIONS": "-c x",
               "PATH": "keep", "PYTHONIOENCODING": "utf-8"}
    names = demo.env_overrides(environ)
    assert "PATH" not in names and "PYTHONIOENCODING" not in names and len(names) == len(environ) - 2
    with pytest.raises(demo.Abort) as err:
        demo.demo_settings(_env_file(tmp_path), environ=environ)
    assert "PGHOSTADDR" in str(err.value) and _no_leak(str(err.value)) and "10.0.0.5" not in str(err.value)


@pytest.mark.parametrize("url", [
    GOOD_URL.replace("/movehome_demo?", "/movehome?"),  # 개발 DB
    GOOD_URL.replace("/movehome_demo?", "/movehome_test?"),  # 테스트 DB
    GOOD_URL.replace("movehome_demo:", "movehome:"),  # 다른 계정
    GOOD_URL.replace("127.0.0.1", "localhost"),  # 이름 해석 없이 숫자 IPv4 루프백만 허용
    GOOD_URL.replace("127.0.0.1", "[::1]"),
    GOOD_URL.replace("127.0.0.1", "10.0.0.5"),  # 원격 호스트
    GOOD_URL.replace("127.0.0.1", "db.example.com"),
    GOOD_URL.replace("127.0.0.1", "127.0.0.1,10.0.0.5"),  # 여러 호스트
    GOOD_URL + "&host=10.0.0.5",  # 쿼리로 호스트 바꾸기
    GOOD_URL + "&hostaddr=10.0.0.5",
    GOOD_URL + "&port=6543",
    GOOD_URL + "&dbname=movehome",
    GOOD_URL + "&user=movehome",
    GOOD_URL + "&service=other",
    GOOD_URL + "&options=-csearch_path%3Dpublic",
    GOOD_URL + "&passfile=x",
    GOOD_URL + "&connect_timeout=1",  # 중복
    f"host=127.0.0.1 user=movehome_demo dbname=movehome_demo password='{FAKE}'",  # 키=값 형식
    "",
])
def test_unsafe_database_targets_are_refused_before_connecting(demo, tmp_path, url):
    with pytest.raises(demo.Abort) as err:
        demo.demo_settings(_env_file(tmp_path, DATABASE_URL=url), environ={})
    assert _no_leak(str(err.value)) and "10.0.0.5" not in str(err.value)


@pytest.mark.parametrize("change", [
    {"CHROMA_HOST": "10.0.0.6"}, {"CHROMA_HOST": "127.0.0.1"}, {"CHROMA_PERSIST_DIR": "C:/movehome/chroma"},
    {"BENEFIT_COLLECTION": "movehome_benefits"}, {"GROQ_API_KEY": "gsk_synthetic_key_0000"}, {"AI_ZERO_RETENTION_CONFIRMED": "true"},
    {"KAKAO_REST_API_KEY": "synthetic"}, {"KAKAO_LOCAL_ENABLED": "true"}, {"IMAGE_ANALYSIS_ENABLED": "true"}, {"IMAGE_EXTERNAL_APPROVED": "true"},
    {"ADMIN_ENABLED": "true"}, {"SCHEDULER_ENABLED": "true"}, {"NEIS_API_KEY": "synthetic"}, {"DATA_GO_KR_SERVICE_KEY": "synthetic"},
    {"APP_ENV": "production"},
])
def test_external_services_and_chroma_must_be_off(demo, tmp_path, change):
    with pytest.raises(demo.Abort) as err:
        demo.demo_settings(_env_file(tmp_path, **change), environ={})
    assert next(iter(change)) in str(err.value) or "설정 값이 올바르지 않습니다" in str(err.value)  # production은 설정 검증에서 먼저 거부
    assert "gsk_synthetic" not in str(err.value) and _no_leak(str(err.value))


def test_serve_checks_connects_and_starts_with_the_same_settings(demo, tmp_path, monkeypatch):
    env_file = _env_file(tmp_path)
    original = demo.demo_settings
    seen = {}
    monkeypatch.setattr(demo, "demo_settings", lambda: seen.setdefault("settings", original(env_file, environ={})))

    class FakeConn:
        class info:
            dbname = "movehome_demo"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_conn(**kwargs):
        seen["conn"] = kwargs
        return FakeConn()

    monkeypatch.setattr(demo, "demo_conn", fake_conn)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, run=kw))
    cwd = os.getcwd()
    try:
        demo.serve(8123)
    finally:
        os.chdir(cwd)
    s = seen["settings"]
    assert seen["conn"] == {"url": s.database_url.get_secret_value(), "read_only": True}  # 확인 연결 = 서버 설정 값
    assert seen["app"].state.settings is s  # 서버는 검사한 설정 객체를 그대로 쓴다(다시 읽지 않음)
    assert seen["run"]["host"] == "127.0.0.1" and seen["run"]["port"] == 8123 and seen["run"]["workers"] == 1
    with pytest.raises(demo.Abort):
        demo.serve(80)


def test_local_ocr_switch_only_adds_local_reading(demo, tmp_path, monkeypatch):
    s = demo.demo_settings(_env_file(tmp_path), environ={})
    from app import ocr
    monkeypatch.setattr(ocr.LocalOcr, "available", property(lambda self: True))
    local = demo.local_ocr_settings(s)
    assert local.image_analysis_enabled and local.image_local_ocr_enabled and not local.image_external_approved
    assert local.groq_api_key is None and s.image_analysis_enabled is False  # 원래 설정 객체는 그대로
    with pytest.raises(demo.Abort):
        demo.local_ocr_settings(s.model_copy(update={"image_external_approved": True}))
    monkeypatch.setattr(ocr.LocalOcr, "available", property(lambda self: False))
    with pytest.raises(demo.Abort):
        demo.local_ocr_settings(s)


def test_rule_chat_switch_needs_no_ai_key(demo, tmp_path):
    s = demo.demo_settings(_env_file(tmp_path), environ={})
    assert demo.rule_chat_settings(s).chat_rule_intents is True and s.chat_rule_intents is False
    from pydantic import SecretStr
    with pytest.raises(demo.Abort):
        demo.rule_chat_settings(s.model_copy(update={"groq_api_key": SecretStr("synthetic")}))


def test_cli_refuses_overrides_without_printing_values():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")} | {
        "PYTHONIOENCODING": "utf-8",
        "DATABASE_URL": f"postgresql://movehome:{quote(FAKE, safe='')}@10.0.0.5:5432/movehome",
        "CHROMA_PERSIST_DIR": "C:/movehome/chroma", "GROQ_API_KEY": "gsk_synthetic_key_0000"}
    run = subprocess.run([sys.executable, "scripts/demo.py", "serve", "--port", "8124"], cwd=BACKEND, env=env, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=120)
    out = run.stdout + run.stderr
    assert run.returncode == 2 and "DATABASE_URL" in out and "CHROMA_PERSIST_DIR" in out and "GROQ_API_KEY" in out, out[-400:]
    assert _no_leak(out) and "10.0.0.5" not in out and "gsk_synthetic" not in out and "시연 서버:" not in out
