"""AI 검증 실행 환경 가드(scripts/ai_verify.py). 합성 설정·합성 키만 쓰고 DB·외부 서비스에 연결하지 않는다."""
import importlib.util
from pathlib import Path
from urllib.parse import quote

import pytest

BACKEND = Path(__file__).resolve().parents[1]
FAKE = "Av p@ss-synthetic"
URL = f"postgresql://movehome_demo:{quote(FAKE, safe='')}@127.0.0.1:5432/movehome_demo?connect_timeout=5"
GOOD = {"APP_ENV": "development", "DATABASE_URL": URL, "CHROMA_HOST": "", "CHROMA_PERSIST_DIR": ".local/ai-verify/chroma",
        "BENEFIT_COLLECTION": "", "APPROVE_GROQ_TEXT": "no", "APPROVE_GROQ_VISION": "no", "APPROVE_KAKAO": "no", "GROQ_API_KEY": "",
        "AI_ZERO_RETENTION_CONFIRMED": "false", "GROQ_DAILY_CALL_LIMIT": "100", "IMAGE_ANALYSIS_ENABLED": "true",
        "IMAGE_LOCAL_OCR_ENABLED": "true", "IMAGE_EXTERNAL_APPROVED": "false", "KAKAO_LOCAL_ENABLED": "false", "KAKAO_REST_API_KEY": "",
        "ADMIN_ENABLED": "false", "SCHEDULER_ENABLED": "false", "CORS_ORIGINS": "http://localhost:5173"}
GROQ_KEY = "gsk_synthetic_not_real_0000"


@pytest.fixture(scope="module")
def av():
    spec = importlib.util.spec_from_file_location("ai_verify_script", BACKEND / "scripts" / "ai_verify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def env(tmp_path, **changes):
    path = tmp_path / ".env.ai-verify"
    path.write_text("\n".join(f"{k}={v}" for k, v in (GOOD | changes).items()) + "\n", encoding="utf-8")
    return path


def problems(av, tmp_path, **changes):
    s, approvals = av.load(env(tmp_path, **changes), environ={})
    return av.problems_of(s, approvals)


def test_default_template_values_pass_and_keep_everything_external_off(av, tmp_path):
    assert problems(av, tmp_path) == []
    s, approvals = av.load(env(tmp_path), environ={})
    lines = av.readiness(s, approvals)
    assert "Groq 텍스트(분류·인용 선택): 꺼짐" in lines[0] and "카카오 REST: 꺼짐" in lines[3] and "켜짐" in lines[2]
    template = av.TEMPLATE
    assert "APPROVE_GROQ_TEXT=no" in template and "AI_ZERO_RETENTION_CONFIRMED=false" in template and "GROQ_API_KEY=\n" in template


@pytest.mark.parametrize("change, needle", [
    ({"DATABASE_URL": URL.replace("movehome_demo?", "movehome?")}, "movehome_demo"),  # 개발 DB 금지
    ({"CHROMA_HOST": "127.0.0.1"}, "CHROMA_HOST"),  # 기존 ChromaDB 서버(231 벡터) 보호
    ({"CHROMA_PERSIST_DIR": "C:/movehome/chroma"}, "CHROMA_PERSIST_DIR"),
    ({"BENEFIT_COLLECTION": "movehome_settlement_x"}, "BENEFIT_COLLECTION"),
    ({"ADMIN_ENABLED": "true"}, "ADMIN_ENABLED"), ({"SCHEDULER_ENABLED": "true"}, "SCHEDULER_ENABLED"),
    ({"NEIS_API_KEY": "synthetic"}, "NEIS_API_KEY"), ({"CORS_ORIGINS": "https://example.org"}, "CORS"),
    ({"GROQ_API_KEY": GROQ_KEY}, "승인 표시"),  # 키만 넣어서는 켜지지 않는다
    ({"GROQ_API_KEY": GROQ_KEY, "APPROVE_GROQ_TEXT": "yes"}, "AI_ZERO_RETENTION_CONFIRMED"),  # ZDR 확인 전 금지
    ({"GROQ_API_KEY": GROQ_KEY, "APPROVE_GROQ_TEXT": "yes", "AI_ZERO_RETENTION_CONFIRMED": "true", "GROQ_DAILY_CALL_LIMIT": "900"}, "GROQ_DAILY"),
    ({"IMAGE_EXTERNAL_APPROVED": "true"}, "APPROVE_GROQ_VISION"),
    ({"KAKAO_LOCAL_ENABLED": "true", "KAKAO_REST_API_KEY": "synthetic"}, "APPROVE_KAKAO"),
    ({"KAKAO_LOCAL_ENABLED": "true", "KAKAO_REST_API_KEY": "synthetic", "APPROVE_KAKAO": "yes", "KAKAO_DAILY_CALL_LIMIT": "1000"}, "KAKAO_DAILY"),
])
def test_each_unsafe_setting_is_refused_without_printing_values(av, tmp_path, change, needle):
    found = problems(av, tmp_path, **change)
    text = "; ".join(found)
    assert found and needle in text and FAKE not in text and quote(FAKE, safe="") not in text and GROQ_KEY not in text


def test_each_provider_is_enabled_separately(av, tmp_path):
    text_only = {"GROQ_API_KEY": GROQ_KEY, "APPROVE_GROQ_TEXT": "yes", "AI_ZERO_RETENTION_CONFIRMED": "true"}
    assert problems(av, tmp_path, **text_only) == []
    s, approvals = av.load(env(tmp_path, **text_only), environ={})
    lines = av.readiness(s, approvals)
    assert "Groq 텍스트(분류·인용 선택): 켜짐" in lines[0] and "Groq 사진(VLM): 꺼짐" in lines[1]
    vision = text_only | {"APPROVE_GROQ_VISION": "yes", "IMAGE_EXTERNAL_APPROVED": "true"}
    assert "허용 목록" in "; ".join(problems(av, tmp_path, **vision))  # 승인 표시만으로는 사진을 보내지 않는다


def test_vision_needs_a_non_empty_allowlist_inside_the_verify_folder(av, tmp_path, monkeypatch):
    root = tmp_path / "ai-verify"
    root.mkdir()
    monkeypatch.setattr(av, "LOCAL_ROOT", root.resolve())
    listed = root / "image_allowlist.txt"
    base = {"GROQ_API_KEY": GROQ_KEY, "APPROVE_GROQ_TEXT": "yes", "APPROVE_GROQ_VISION": "yes", "AI_ZERO_RETENTION_CONFIRMED": "true",
            "IMAGE_EXTERNAL_APPROVED": "true", "IMAGE_EXTERNAL_ALLOWLIST": str(listed), "CHROMA_PERSIST_DIR": str(root / "chroma")}
    listed.write_text("", encoding="utf-8")
    assert "비어 있음" in "; ".join(problems(av, tmp_path, **base))
    listed.write_text("a" * 64 + chr(10), encoding="utf-8")
    assert problems(av, tmp_path, **base) == []
    outside = tmp_path / "list.txt"
    outside.write_text("a" * 64 + chr(10), encoding="utf-8")
    assert "허용 목록" in "; ".join(problems(av, tmp_path, **(base | {"IMAGE_EXTERNAL_ALLOWLIST": str(outside)})))


def test_environment_overrides_and_production_are_refused(av, tmp_path):
    with pytest.raises(av.Abort):
        av.load(env(tmp_path), environ={"DATABASE_URL": "postgresql://x@127.0.0.1/movehome"})
    with pytest.raises(av.Abort):
        av.load(env(tmp_path), environ={"PGHOST": "10.0.0.1"})
    with pytest.raises(av.Abort):  # 운영 설정은 쿠키 Secure 없이 검증 단계에서 거부된다
        av.load(env(tmp_path, APP_ENV="production"), environ={})
    with pytest.raises(av.Abort):
        av.load(env(tmp_path, DATABASE_URL="${OTHER}"), environ={})


def test_env_file_must_be_git_ignored(av, tmp_path):
    s, approvals = av.load(env(tmp_path), environ={})
    assert "Git 제외" in "; ".join(av.problems_of(s, approvals, ignored=False))
    assert av.git_ignored(BACKEND / ".env.ai-verify")  # 저장소 규칙(.env.*)
