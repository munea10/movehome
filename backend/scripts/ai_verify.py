"""AI·외부 API 검증 전용 실행 환경(내부 검증용, 운영 공개 아님). 기존 시연(scripts/demo.py, .env.demo)과 분리한다.

사용(backend 폴더에서):
    .venv/Scripts/python.exe scripts/ai_verify.py init     # backend/.env.ai-verify 템플릿(키 없음, 외부 호출 모두 꺼짐). 있으면 그대로 둔다
    .venv/Scripts/python.exe scripts/ai_verify.py check    # 설정·가드 검사(값은 출력하지 않음). 문제가 있으면 종료 코드 2
    .venv/Scripts/python.exe scripts/ai_verify.py serve    # 검사 통과 시 127.0.0.1:8010 단일 워커로 실행
    .venv/Scripts/python.exe scripts/ai_verify.py eval intent|rag|notice [--synthetic]
                                                           # 검사 통과 시 평가. --synthetic은 외부 호출 없이 평가 도구만 점검

보호 조건(check가 모두 확인하고, serve·eval은 같은 설정 객체를 그대로 쓴다)
- backend/.env.ai-verify 파일만 읽는다(환경변수·PG* 덮어쓰기 거부, 변수 참조 거부). 파일은 Git 제외(.env.*)여야 한다.
- DB는 시연 DB(movehome_demo, 전용 최소 권한 계정, 127.0.0.1)만. 개발 DB(movehome)·테스트 DB 연결 금지.
- ChromaDB 서버(CHROMA_HOST)는 쓰지 않는다(기존 컬렉션 231개 보호). 벡터 색인은 backend/.local/ai-verify/ 아래 로컬 폴더만.
  정착 상담 색인은 활성 색인의 모든 문서가 이용 가능(사람 승인 또는 자동 판정 사용 가능)일 때만 쓴다.
- 외부 제공자는 하나씩 따로 켠다: APPROVE_GROQ_TEXT·APPROVE_GROQ_VISION·APPROVE_KAKAO=yes(B 승인 표시)와 인증키가 모두 있어야 한다.
  Groq는 AI_ZERO_RETENTION_CONFIRMED=true(B가 콘솔에서 확인)일 때만, 일일 상한은 낮게(Groq 200·카카오 300 이하).
  사진 외부 전송은 IMAGE_EXTERNAL_APPROVED=true(팀 제작 합성 이미지 전용)와 APPROVE_GROQ_VISION=yes가 함께 있어야 한다.
- 관리자·예약 수집·수집용 인증키(DATA_GO_KR·NEIS)는 끈다. 운영(APP_ENV=production) 불가.
- 비밀번호·인증키·접속 문자열은 어떤 출력에도 쓰지 않는다.
"""
import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
ENV_FILE = BACKEND / ".env.ai-verify"
LOCAL_ROOT = (BACKEND / ".local" / "ai-verify").resolve()
APPROVALS = ("APPROVE_GROQ_TEXT", "APPROVE_GROQ_VISION", "APPROVE_KAKAO")
MAX_GROQ_DAILY, MAX_KAKAO_DAILY = 200, 300
DEFAULT_PORT = 8010

TEMPLATE = """# MoveHome AI·외부 API 검증 전용 설정(내부 검증, 운영 공개 아님). Git 제외. 이 파일만 읽는다(환경변수 덮어쓰기 거부).
# 실행: python scripts/ai_verify.py check → serve 또는 eval. 인증키는 B가 이 파일에 직접 넣는다(채팅·문서·로그에 붙이지 않는다).
APP_ENV=development
LOG_LEVEL=INFO
# 시연 DB와 같은 값(전용 계정 movehome_demo). backend/.env.demo의 DATABASE_URL을 그대로 옮긴다.
DATABASE_URL=
# 벡터 색인: ChromaDB 서버는 쓰지 않는다. 승인 문서만으로 만든 로컬 후보 색인 폴더(backend/.local/ai-verify/ 아래)
CHROMA_HOST=
CHROMA_PERSIST_DIR=.local/ai-verify/chroma
BENEFIT_COLLECTION=
# 외부 제공자는 하나씩 승인 후 켠다(yes일 때만). 승인 표시는 B만 바꾼다.
APPROVE_GROQ_TEXT=no
APPROVE_GROQ_VISION=no
APPROVE_KAKAO=no
GROQ_API_KEY=
AI_TEXT_MODEL=openai/gpt-oss-20b
AI_INTENT_MODEL=openai/gpt-oss-20b
AI_VISION_MODEL=qwen/qwen3.8-27b
# Groq 콘솔 Settings > Data Controls에서 Zero Data Retention을 켠 것을 B가 직접 확인한 뒤에만 true
AI_ZERO_RETENTION_CONFIRMED=false
GROQ_DAILY_CALL_LIMIT=100
# 사진: 로컬 OCR은 항상 쓸 수 있다. 외부 전송은 팀 제작 합성 이미지 검증에서만(APPROVE_GROQ_VISION과 함께)
IMAGE_ANALYSIS_ENABLED=true
IMAGE_LOCAL_OCR_ENABLED=true
IMAGE_EXTERNAL_APPROVED=false
IMAGE_EXTERNAL_ALLOWLIST=.local/ai-verify/image_allowlist.txt
KAKAO_LOCAL_ENABLED=false
KAKAO_REST_API_KEY=
KAKAO_DAILY_CALL_LIMIT=200
# 끄는 항목
ADMIN_ENABLED=false
SCHEDULER_ENABLED=false
DATA_GO_KR_SERVICE_KEY=
NEIS_API_KEY=
RENT_CSV_INTERNAL_ENABLED=true
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
SESSION_COOKIE_SECURE=false
"""


def _demo():
    spec = importlib.util.spec_from_file_location("movehome_demo_tools", BACKEND / "scripts" / "demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _demo()
Abort = demo.Abort


def git_ignored(path: Path) -> bool:
    try:
        done = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=BACKEND, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def load(env_file: Path = ENV_FILE, environ=None):
    """(설정, 승인 표시). 설정은 파일 값만으로 만든다."""
    from dotenv import dotenv_values
    from pydantic import ValidationError

    from app.config import Settings
    overrides = demo.env_overrides(environ)
    if overrides:
        raise Abort("환경변수로 검증 설정·DB 접속 대상을 덮어쓸 수 없습니다(해제 후 다시 실행): " + ", ".join(overrides))
    if not Path(env_file).exists():
        raise Abort("backend/.env.ai-verify가 없습니다. 먼저 init을 실행하세요.")
    values = dotenv_values(env_file, encoding="utf-8", interpolate=False)
    if any(v is not None and "${" in v for v in values.values()):
        raise Abort("검증 설정 파일에서는 변수 참조를 사용할 수 없습니다(값은 표시하지 않음).")
    approvals = {key: (values.get(key) or "").strip().lower() == "yes" for key in APPROVALS}

    class FileOnlySettings(Settings):
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
            return (init_settings,)

    fields = {k.lower(): v for k, v in values.items() if v is not None and k.lower() in Settings.model_fields}
    try:
        settings = FileOnlySettings(_env_file=None, **fields)
    except ValidationError as exc:
        names = sorted({str(e["loc"][0]) if e.get("loc") else "설정 전체" for e in exc.errors(include_input=False, include_context=False)})
        raise Abort("검증 설정 값이 올바르지 않습니다: " + ", ".join(names) + "(값은 표시하지 않음)") from None
    return settings, approvals


def problems_of(s, approvals: dict[str, bool], *, ignored: bool = True) -> list[str]:
    out = []
    if not ignored:
        out.append(".env.ai-verify가 Git 제외 대상이 아님")
    if s.app_env != "development":
        out.append("APP_ENV=development가 아님")
    try:
        demo.check_demo_dsn(s.database_url.get_secret_value() if s.database_url else None)
    except Abort as exc:
        out.append(str(exc))
    if s.chroma_host:
        out.append("CHROMA_HOST가 설정됨(기존 ChromaDB 서버 사용 금지, 로컬 폴더만)")
    if s.chroma_persist_dir:
        target = (BACKEND / s.chroma_persist_dir).resolve()
        if LOCAL_ROOT != target and LOCAL_ROOT not in target.parents:
            out.append("CHROMA_PERSIST_DIR가 backend/.local/ai-verify/ 아래가 아님")
    if s.benefit_collection and not s.benefit_collection.startswith("movehome_benefits_"):
        out.append("BENEFIT_COLLECTION이 혜택 전용 컬렉션 이름이 아님")
    for name, bad in (("ADMIN_ENABLED", s.admin_enabled), ("SCHEDULER_ENABLED", s.scheduler_enabled),
                      ("DATA_GO_KR_SERVICE_KEY", s.data_go_kr_service_key is not None), ("NEIS_API_KEY", s.neis_api_key is not None)):
        if bad:
            out.append(f"{name}가 설정됨(검증 환경에서는 끔)")
    if any(o.strip().rstrip("/") not in ("http://localhost:5173", "http://127.0.0.1:5173") for o in s.cors_origins.split(",") if o.strip()):
        out.append("CORS_ORIGINS는 로컬 프런트 주소만")
    groq = s.groq_api_key is not None
    if groq and not (approvals["APPROVE_GROQ_TEXT"] or approvals["APPROVE_GROQ_VISION"]):
        out.append("GROQ_API_KEY가 있지만 Groq 사용 승인 표시(APPROVE_GROQ_TEXT·APPROVE_GROQ_VISION)가 없음")
    if (approvals["APPROVE_GROQ_TEXT"] or approvals["APPROVE_GROQ_VISION"]) and groq:
        if not s.ai_zero_retention_confirmed:
            out.append("AI_ZERO_RETENTION_CONFIRMED=true가 아님(B가 Groq 콘솔 Data Controls에서 확인해야 함)")
        if s.groq_daily_call_limit > MAX_GROQ_DAILY:
            out.append(f"GROQ_DAILY_CALL_LIMIT은 {MAX_GROQ_DAILY} 이하")
    if s.image_external_approved and not (approvals["APPROVE_GROQ_VISION"] and groq):
        out.append("IMAGE_EXTERNAL_APPROVED에는 APPROVE_GROQ_VISION=yes와 Groq 키가 함께 필요")
    if s.image_external_approved:
        from app.vision import load_allowlist
        target = (BACKEND / (s.image_external_allowlist or "")).resolve()
        if not s.image_external_allowlist or (LOCAL_ROOT != target.parent and LOCAL_ROOT not in target.parents):
            out.append("IMAGE_EXTERNAL_APPROVED에는 backend/.local/ai-verify/ 아래 평가용 이미지 허용 목록(IMAGE_EXTERNAL_ALLOWLIST)이 필요")
        elif not load_allowlist(str(target)):
            out.append("이미지 허용 목록이 비어 있음(python scripts/ai_verify.py prepare)")
    if approvals["APPROVE_GROQ_VISION"] and not approvals["APPROVE_GROQ_TEXT"] and groq:
        out.append("사진만 승인한 경우에도 상담 텍스트 호출이 열린다: APPROVE_GROQ_TEXT도 승인 표시가 필요")
    if s.kakao_local_enabled:
        if not approvals["APPROVE_KAKAO"]:
            out.append("KAKAO_LOCAL_ENABLED인데 APPROVE_KAKAO=yes가 아님")
        if s.kakao_daily_call_limit > MAX_KAKAO_DAILY:
            out.append(f"KAKAO_DAILY_CALL_LIMIT은 {MAX_KAKAO_DAILY} 이하")
    elif s.kakao_rest_api_key is not None and not approvals["APPROVE_KAKAO"]:
        out.append("KAKAO_REST_API_KEY가 있지만 APPROVE_KAKAO=yes가 아님")
    return out


def readiness(s, approvals: dict[str, bool]) -> list[str]:
    groq_on = s.groq_api_key is not None and s.ai_zero_retention_confirmed
    return [
        f"Groq 텍스트(분류·인용 선택): {'켜짐' if groq_on and approvals['APPROVE_GROQ_TEXT'] else '꺼짐'} (모델 {s.ai_text_model}, 일일 상한 {s.groq_daily_call_limit})",
        f"Groq 사진(VLM): {'켜짐' if groq_on and approvals['APPROVE_GROQ_VISION'] and s.image_external_approved else '꺼짐'} (모델 {s.ai_vision_model}, Preview)",
        f"사진 로컬 OCR(외부 전송 없음): {'켜짐' if s.image_analysis_enabled and s.image_local_ocr_enabled else '꺼짐'}",
        f"카카오 REST: {'켜짐' if s.kakao_local_enabled and approvals['APPROVE_KAKAO'] else '꺼짐'} (일일 상한 {s.kakao_daily_call_limit})",
        f"벡터 색인 폴더: {s.chroma_persist_dir or '없음'}, 혜택 근거 색인: {s.benefit_collection or '없음(정형 조회만)'}",
    ]


def index_problems(s, conn) -> list[str]:
    """정착 상담 활성 색인이 있으면 그 DB의 모든 문서가 이용 가능해야 한다(미승인 문서가 든 색인은 외부 AI로 보내지 않게 막는다)."""
    from app import rights
    if not conn.execute("SELECT to_regclass('vector_indexes') AS t").fetchone()["t"]:
        return []
    if conn.execute("SELECT 1 FROM vector_indexes WHERE status = 'active'").fetchone() is None:
        return []
    cols = {r["column_name"] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'documents'")}
    where = " WHERE withdrawn_at IS NULL" if "withdrawn_at" in cols else ""
    docs = conn.execute(f"SELECT id, url, license, content_sha256 FROM documents{where}").fetchall()
    unusable = [d for d in docs if not rights.usable(d["id"], d["content_sha256"], url=d["url"], license=d["license"])]
    return [f"활성 정착 색인 DB에 이용 미승인 문서 {len(unusable)}건(이 색인으로 외부 AI 호출 금지)"] if unusable else []


def checked(env_file: Path = ENV_FILE, environ=None):
    s, approvals = load(env_file, environ)
    problems = problems_of(s, approvals, ignored=git_ignored(Path(env_file)))
    if not problems:
        with demo.demo_conn(url=s.database_url.get_secret_value(), read_only=True) as conn:
            problems += index_problems(s, conn)
    if problems:
        raise Abort("AI 검증 환경을 시작하지 않습니다: " + "; ".join(problems))
    return s, approvals


def prepare() -> None:
    """검증 환경 준비(외부 호출 없음): ① 평가용 합성 이미지 허용 목록 ② 이용 가능 문서만 시연 DB에 복사 ③ 로컬 정착·혜택 색인.
    개발 DB는 읽기만 한다. 시연 DB에는 문서·색인 기록 행만 더한다(기존 실제 데이터는 바꾸지 않음). 기존 ChromaDB 서버는 쓰지 않는다."""
    os.chdir(BACKEND)
    s, approvals = load()
    problems = problems_of(s, approvals, ignored=git_ignored(ENV_FILE))
    problems = [p for p in problems if "허용 목록" not in p]
    if problems:
        raise Abort("준비를 시작하지 않습니다: " + "; ".join(problems))
    if not s.chroma_persist_dir:
        raise Abort("CHROMA_PERSIST_DIR가 필요합니다(backend/.local/ai-verify/ 아래).")
    LOCAL_ROOT.mkdir(parents=True, exist_ok=True)
    # ① 허용 목록: 팀 제작 합성 이미지(eval 세트)만. 검증·메타데이터 제거 뒤 사본의 해시.
    from app.image_input import ImageUpload, validate_image
    from app.vision import image_digest
    from eval import item_images, notice_images
    blobs = [notice_images.render(i) for name in ("notice_15", "notice_holdout_5") for i in notice_images.load(name)]
    blobs += [item_images.render(i) for i in item_images.load()]
    digests = sorted({image_digest(validate_image(ImageUpload(bytearray(b), "image/png", "png"))) for b in blobs})
    (LOCAL_ROOT / "image_allowlist.txt").write_text(chr(10).join(digests) + chr(10), encoding="utf-8")
    print(f"이미지 허용 목록: {len(digests)}장(평가용 합성 이미지)")
    # ② 이용 가능 문서만 복사(사람 확인 기록 또는 자동 판정 사용 가능). 미승인 문서는 넣지 않는다.
    import psycopg
    from psycopg.rows import dict_row

    from app import rights
    dev_url = demo.env_value(BACKEND / ".env", "DATABASE_URL")
    with psycopg.connect(dev_url, row_factory=dict_row, connect_timeout=5, options="-c default_transaction_read_only=on") as dev:
        rows = dev.execute("SELECT * FROM documents WHERE withdrawn_at IS NULL ORDER BY id").fetchall()
    usable = [r for r in rows if rights.usable(r["id"], r["content_sha256"], url=r["url"], license=r["license"])]
    cols = ["id", "title", "provider", "url", "district_code", "category", "license", "base_date", "content_sha256", "chunk_count", "source_id",
            "collected_at", "body", "updated_at"]
    with demo.demo_conn(url=s.database_url.get_secret_value()) as conn:
        for r in usable:
            conn.execute(f"INSERT INTO documents ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) ON CONFLICT (id) DO NOTHING",
                         [r[c] for c in cols])
        print(f"정착 문서: 이용 가능 {len(usable)}건 복사(전체 {len(rows)}건 중, 미승인 {len(rows) - len(usable)}건 제외)")
        # ③ 로컬 색인(이 폴더만). 정착 색인은 이용 가능 문서만으로 만든다(build_index가 다시 걸러 낸다).
        import chromadb
        from datetime import datetime

        from app import benefit_rag, rag_index
        from app.embeddings import E5Embedder
        client = chromadb.PersistentClient(path=str((BACKEND / s.chroma_persist_dir).resolve()))
        embedder = E5Embedder(s.embedding_dir)
        result = rag_index.build_index(conn, client, embedder, now=datetime.now(demo.KST))
        print(f"정착 색인: {result.collection}, 문서 {result.documents}건, 조각 {result.chunks}개({'재사용' if result.reused else '새로 만듦'})")
        name, chunks = benefit_rag.build_index(conn, client, embedder, now=datetime.now(demo.KST))
        print(f"혜택 색인: {name}, 조각 {chunks}개 → .env.ai-verify의 BENEFIT_COLLECTION에 넣는다")
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    lines = [f"BENEFIT_COLLECTION={name}" if line.startswith("BENEFIT_COLLECTION=") else line for line in lines]
    if not any(line.startswith("IMAGE_EXTERNAL_ALLOWLIST=") for line in lines):
        lines.append("IMAGE_EXTERNAL_ALLOWLIST=.local/ai-verify/image_allowlist.txt")
    ENV_FILE.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")


def init() -> None:
    if ENV_FILE.exists():
        print("backend/.env.ai-verify가 이미 있어 그대로 둡니다.")
        return
    ENV_FILE.write_text(TEMPLATE, encoding="utf-8")
    if not git_ignored(ENV_FILE):
        ENV_FILE.unlink()
        raise Abort(".env.ai-verify가 Git 제외 대상이 아니어서 만들지 않았습니다.")
    print("backend/.env.ai-verify 템플릿을 만들었습니다(외부 호출 모두 꺼짐). DATABASE_URL은 .env.demo 값을 B가 옮겨 넣으세요.")


def serve(port: int) -> None:
    if not 1024 <= port <= 65535:
        raise Abort("포트는 1024~65535")
    os.chdir(BACKEND)
    s, approvals = checked()
    from app.main import create_app
    app = create_app(s)
    print("AI 검증 서버: http://127.0.0.1:%d (DB=movehome_demo)\n- " % port + "\n- ".join(readiness(s, approvals)), flush=True)
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=port, workers=1, reload=False)


def run_eval(kind: str, synthetic: bool) -> None:
    os.chdir(BACKEND)
    s, approvals = checked()
    if not synthetic:
        need = "APPROVE_GROQ_VISION" if kind in ("notice", "holdout", "waste") else "APPROVE_GROQ_TEXT"
        if not approvals[need] or s.groq_api_key is None or not s.ai_zero_retention_confirmed:
            raise Abort(f"실제 평가에는 {need}=yes·Groq 키·ZDR 확인이 필요합니다(지금은 --synthetic만 가능).")
    import app.config as config
    config.get_settings.cache_clear()
    config.get_settings = lambda: s  # 평가 도구가 검사한 설정 객체만 쓰게 한다
    sys.path.insert(0, str(BACKEND / "eval"))
    from eval import run_eval as runner
    record = None if synthetic else LOCAL_ROOT / f"eval_{kind}.json"  # 합성 질문·공식 자료 인용만 담긴 채점표(Git 제외 폴더)
    if kind in ("notice", "holdout"):
        runner.notice(live=not synthetic, record=record, name="notice_holdout_5" if kind == "holdout" else "notice_15")
    elif kind == "waste":
        runner.waste(record=record)
    else:
        # 분당 토큰 한도(무료 8,000)를 넘지 않게 문항 사이를 쉰다.
        runner.run(kind, fake=synthetic, pause=8.0 if kind == "intent" else 20.0, record=record)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python scripts/ai_verify.py")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("check")
    sub.add_parser("prepare")
    serve_p = sub.add_parser("serve")
    serve_p.add_argument("--port", type=int, default=DEFAULT_PORT)
    eval_p = sub.add_parser("eval")
    eval_p.add_argument("kind", choices=["intent", "rag", "notice", "holdout", "waste"])
    eval_p.add_argument("--synthetic", action="store_true", help="외부 호출 없이 평가 도구만 점검(점수 의미 없음)")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.command == "init":
            init()
        elif args.command == "prepare":
            prepare()
        elif args.command == "check":
            s, approvals = checked()
            print("검사 통과(값은 표시하지 않음)\n- " + "\n- ".join(readiness(s, approvals)))
        elif args.command == "serve":
            serve(args.port)
        else:
            run_eval(args.kind, args.synthetic)
    except Abort as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - 원문에 접속 정보가 섞일 수 있다
        print(f"오류({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
