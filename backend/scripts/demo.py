"""시연용 DB(movehome_demo) 구성·적재·확인·실행 도구(내부 시연 전용, 운영 공개용 아님).

사용(backend 폴더에서, Windows PowerShell 또는 Git Bash):
    .venv/Scripts/python.exe scripts/demo.py setup     # 최소 권한 전용 계정·DB 생성(이미 있으면 상태만 확인, 삭제·초기화 없음)
    .venv/Scripts/python.exe scripts/demo.py migrate   # movehome_demo에만 0001~최신 마이그레이션 적용(대상 DB·계정 확인 후)
    .venv/Scripts/python.exe scripts/demo.py load      # 실제 원천 파일·개발 DB 혜택(읽기 전용)을 기존 수집 함수로 적재
    .venv/Scripts/python.exe scripts/demo.py check     # 적재 건수·출처·수집 이력 확인
    .venv/Scripts/python.exe scripts/demo.py serve     # backend/.env.demo만 읽고 시연 서버 실행(127.0.0.1:8000, 환경변수 덮어쓰기 거부)

원칙
- 개발 DB(movehome)·테스트 DB(movehome_test)는 바꾸지 않는다. 개발 DB 혜택은 읽기 전용 트랜잭션으로 읽어 복사만 한다.
- 다른 Worktree의 원천 파일은 읽기만 한다(해시는 수집기가 확인).
- 전용 계정 movehome_demo: 슈퍼유저·DB/역할 생성·복제·RLS 우회 권한 없음, movehome_demo DB의 소유자. 비밀번호는 임의 생성해
  backend/.env.demo(Git 제외)에만 저장하고 출력하지 않는다. 서버에는 로컬에서 계산한 SCRAM 해시만 보낸다.
- serve는 .env.demo 파일만으로 설정을 확정하고(환경변수 미반영, 덮어쓰기·PG* 변수는 거부) 그 설정 객체로 확인·연결·서버 시작을 한다.
  로컬 단일 호스트·movehome_demo DB·계정·허용 옵션만 받고, 127.0.0.1에만 바인딩한다. backend/.env는 읽지 않는다. 카카오 REST·Groq·VLM·관리자·예약 수집·혜택 RAG는 꺼 둔다.
  내부 검증용 전월세 CSV 통계는 APP_ENV=development인 이 시연 환경에서만 켠다(RENT_CSV_INTERNAL_ENABLED=true).
- 접속 문자열·비밀번호는 어떤 출력에도 쓰지 않는다(DB 이름·계정 이름만).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

DEMO = "movehome_demo"
ENV_DEMO = BACKEND / ".env.demo"
KST = ZoneInfo("Asia/Seoul")
RAW = {
    "rent": Path("C:/movehome/movehome-rent/data/raw"),
    "station": Path("C:/movehome/movehome-station-waste/data/raw"),
    "school": Path("C:/movehome/movehome-school-map/data/raw"),
}
# DATA-04 공식 파일을 받았을 때 기록한 출처·시각(movehome_test.real_data0304.public_data_files와 같은 값)
WASTE_DOWNLOAD_URL = "https://file.localdata.go.kr/file/household_waste_info/info"
WASTE_DOWNLOADED_AT = datetime(2026, 11, 28, 1, 23, tzinfo=timezone.utc)
# NEIS 원본 응답을 저장한 날(파일 이름 neis_schoolInfo_C10_20261128.json) — 학교 수집 기준일로 쓴다
NEIS_SAVED_AT = datetime(2026, 11, 28, 9, 0, tzinfo=KST)


class Abort(Exception):
    pass


def env_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip() or None
    return None


def with_db(url: str, db: str) -> str:
    return re.sub(r"/[^/?]+(\?|$)", lambda m: f"/{db}{m.group(1)}", url, count=1) if re.match(r"^postgres(?:ql)?://[^/]+/", url) else url


def scram(password: str, iterations: int = 4096) -> str:
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    client = hmac.new(salted, b"Client Key", "sha256").digest()
    server = hmac.new(salted, b"Server Key", "sha256").digest()
    b = lambda x: base64.b64encode(x).decode("ascii")  # noqa: E731
    return f"SCRAM-SHA-256${iterations}:{b(salt)}${b(hashlib.sha256(client).digest())}:{b(server)}"


def admin_url() -> str:
    """개발 환경 슈퍼유저 접속(backend/.env). 계정·DB 생성과 개발 DB 읽기 전용 복사에만 쓴다."""
    url = env_value(BACKEND / ".env", "DATABASE_URL")
    if not url:
        raise Abort("backend/.env의 DATABASE_URL이 없습니다.")
    return url


# ── 접속 대상 고정 ──────────────────────────────────────────
# 시연 도구는 backend/.env.demo만 신뢰한다. 환경변수로 설정·libpq 접속 대상을 덮어쓰면 검사와 실제 연결이 어긋날 수 있어 거부한다.
DSN_KEYS = {"host", "port", "dbname", "user", "password", "connect_timeout", "application_name"}
DSN_QUERY_KEYS = {"connect_timeout", "application_name"}


def env_overrides(environ=None) -> list[str]:
    """설정(Settings 필드·MOVEHOME_ENV_FILE)이나 libpq 접속 대상(PG*)을 바꾸는 환경변수 이름(값은 보지 않는다)."""
    from app.config import Settings
    environ = os.environ if environ is None else environ
    fields = {name.upper() for name in Settings.model_fields} | {"MOVEHOME_ENV_FILE"}
    return sorted(n for n in environ if n.upper() in fields or n.upper().startswith("PG"))


def check_demo_dsn(url: str | None) -> dict:
    """libpq 해석 결과로 시연 DB의 127.0.0.1 호스트·전용 DB와 계정·허용 옵션을 검사한다."""
    from urllib.parse import parse_qsl, urlsplit

    from psycopg.conninfo import conninfo_to_dict
    if not url or not re.match(r"(?i)^postgres(?:ql)?://", url):
        raise Abort("시연 DATABASE_URL은 postgresql:// URL이어야 합니다(키=값·서비스 형식 미지원).")
    try:
        query = parse_qsl(urlsplit(url).query, keep_blank_values=True)
        params = conninfo_to_dict(url)
    except Exception:  # noqa: BLE001 - 원문에 값이 섞일 수 있다
        raise Abort("시연 DATABASE_URL을 해석하지 못했습니다(값은 표시하지 않음).") from None
    names = [k for k, _ in query]
    problems = []
    if len(names) != len(set(names)):
        problems.append("중복된 쿼리 옵션")
    if set(names) - DSN_QUERY_KEYS:
        problems.append("허용하지 않는 쿼리 옵션 " + ",".join(sorted(set(names) - DSN_QUERY_KEYS)))
    if set(params) - DSN_KEYS:
        problems.append("허용하지 않는 접속 옵션 " + ",".join(sorted(set(params) - DSN_KEYS)))
    host, port = params.get("host", ""), str(params.get("port", "5432"))
    if host != "127.0.0.1":
        problems.append("시연 DB 호스트는 127.0.0.1만 사용할 수 있습니다")
    if not port.isdigit():
        problems.append("포트가 하나의 숫자가 아님")
    if params.get("dbname") != DEMO or params.get("user") != DEMO:
        problems.append(f"DB·계정이 {DEMO}가 아님(개발·테스트 DB 사용 불가)")
    if problems:
        raise Abort("시연 DB 접속 설정 거부: " + "; ".join(problems))
    return params


def demo_url() -> str:
    overrides = env_overrides()
    if overrides:
        raise Abort("환경변수로 시연 설정·DB 접속 대상을 덮어쓸 수 없습니다(해제 후 다시 실행): " + ", ".join(overrides))
    url = env_value(ENV_DEMO, "DATABASE_URL")
    if not url:
        raise Abort("backend/.env.demo가 없습니다. 먼저 setup을 실행하세요.")
    check_demo_dsn(url)
    return url


def verify_target(conn: psycopg.Connection) -> None:
    who = conn.execute("SELECT current_database() AS db, current_user AS usr, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS su").fetchone()
    if who["db"] != DEMO or who["usr"] != DEMO or who["su"]:
        raise Abort(f"대상 확인 실패: 시연 DB·전용 계정이 아닙니다(db={who['db']}, user={who['usr']}). 아무것도 바꾸지 않았습니다.")


def demo_conn(autocommit: bool = True, url: str | None = None, read_only: bool = False) -> psycopg.Connection:
    conn = psycopg.connect(url or demo_url(), autocommit=autocommit, row_factory=dict_row, connect_timeout=5,
                           **({"options": "-c default_transaction_read_only=on"} if read_only else {}))
    try:
        verify_target(conn)
    except Abort:
        conn.close()
        raise
    return conn


ENV_TEMPLATE = """# MoveHome 시연 전용 설정(내부 시연, 운영 공개 아님). Git 제외(.gitignore의 .env.*). 실제 인증키를 넣지 않는다.
# 실행: python scripts/demo.py serve (이 파일의 값을 변수 치환 없이 읽는다)
APP_ENV=development
LOG_LEVEL=INFO
DATABASE_URL={url}
# 정착 상담 벡터 색인·혜택 RAG·외부 AI·사진 분석·카카오 REST·관리자·예약 수집은 끈다
CHROMA_HOST=
CHROMA_PERSIST_DIR=
BENEFIT_COLLECTION=
GROQ_API_KEY=
AI_ZERO_RETENTION_CONFIRMED=false
IMAGE_ANALYSIS_ENABLED=false
KAKAO_LOCAL_ENABLED=false
KAKAO_REST_API_KEY=
NEIS_API_KEY=
DATA_GO_KR_SERVICE_KEY=
ADMIN_ENABLED=false
SCHEDULER_ENABLED=false
# 내부 검증용 전월세 CSV 통계(사용자 공개 범위 미확인): 이 내부 시연 환경에서만 사용
RENT_CSV_INTERNAL_ENABLED=true
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
SESSION_COOKIE_SECURE=false
"""


def setup() -> None:
    admin = admin_url()
    with psycopg.connect(admin, autocommit=True, row_factory=dict_row, connect_timeout=5) as c:
        role = c.execute("SELECT rolsuper FROM pg_roles WHERE rolname = %s", (DEMO,)).fetchone()
        db = c.execute("SELECT pg_get_userbyid(datdba) AS owner FROM pg_database WHERE datname = %s", (DEMO,)).fetchone()
        print(f"현재 상태: 전용 계정 {'있음' if role else '없음'}, 시연 DB {'있음(소유자 ' + db['owner'] + ')' if db else '없음'}, "
              f".env.demo {'있음' if ENV_DEMO.exists() else '없음'}")
        if role and not ENV_DEMO.exists():
            raise Abort("전용 계정은 있지만 .env.demo가 없습니다. 비밀번호를 알 수 없으므로 자동으로 바꾸지 않습니다(수동 확인 필요).")
        if role and role["rolsuper"]:
            raise Abort("movehome_demo 계정이 슈퍼유저입니다. 최소 권한 계정이 아니므로 중단합니다.")
        if not role:
            password = secrets.token_urlsafe(32)
            user_host = re.match(r"^(postgres(?:ql)?://)[^@]*@([^/]+)/", admin)
            url = f"{user_host.group(1)}{DEMO}:{password}@{user_host.group(2)}/{DEMO}"
            ENV_DEMO.write_text(ENV_TEMPLATE.format(url=url), encoding="utf-8")
            try:
                c.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT "
                                  "CONNECTION LIMIT 20 PASSWORD {}").format(sql.Identifier(DEMO), sql.Literal(scram(password))))
            except psycopg.Error:
                ENV_DEMO.unlink()
                raise
            print("전용 계정 movehome_demo 생성(임의 비밀번호, .env.demo에만 저장·표시하지 않음)")
        if not db:
            c.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(DEMO), sql.Identifier(DEMO)))
            print("시연 DB movehome_demo 생성(소유자 movehome_demo)")
        elif db["owner"] != DEMO:
            raise Abort("movehome_demo DB의 소유자가 전용 계정이 아닙니다. 바꾸지 않고 중단합니다.")
    with psycopg.connect(with_db(admin, DEMO), autocommit=True, connect_timeout=5) as d:
        # 시연 DB에는 전용 계정(소유자)과 관리용 슈퍼유저만 접속한다. 기존 DB의 권한은 바꾸지 않는다.
        d.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(DEMO)))
    with demo_conn() as conn:
        print(f"확인: 연결 DB={conn.info.dbname}, 계정={DEMO}, 슈퍼유저 아님")


def migrate() -> None:
    from app.db.migrate import migrate as run
    with demo_conn() as conn:
        applied = run(conn)
        versions = [r["version"] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
    print(f"movehome_demo 마이그레이션: 이번 적용 {applied or '없음(이미 최신)'}, 적용된 전체 {versions[0]}~{versions[-1]} ({len(versions)}개)")


def _copy_benefits(conn: psycopg.Connection) -> None:
    """개발 DB의 DATA-01 혜택(읽기 전용)을 그대로 복사한다. 이미 있는 ID는 건드리지 않는다."""
    with psycopg.connect(with_db(admin_url(), "movehome"), row_factory=dict_row, connect_timeout=5,
                         options="-c default_transaction_read_only=on") as dev:
        if dev.info.dbname != "movehome":
            raise Abort("개발 DB 확인 실패")
        cols = [r["column_name"] for r in dev.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'benefits' ORDER BY ordinal_position").fetchall()]
        rows = dev.execute(sql.SQL("SELECT {} FROM benefits ORDER BY id").format(sql.SQL(", ").join(map(sql.Identifier, cols)))).fetchall()
        source = dev.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-01'").fetchone()
        jobs = dev.execute("SELECT id, dataset, status, trigger, created_at, started_at, finished_at, processed_count, base_date, failure_code, "
                           "kept_existing_data, stats FROM collection_jobs WHERE dataset = 'benefits' ORDER BY created_at").fetchall()
    insert = sql.SQL("INSERT INTO benefits ({}) VALUES ({}) ON CONFLICT (id) DO NOTHING").format(
        sql.SQL(", ").join(map(sql.Identifier, cols)), sql.SQL(", ").join(sql.Placeholder() * len(cols)))
    with conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(insert, [tuple(r[c] for c in cols) for r in rows])
        conn.execute("UPDATE data_sources SET base_date = %s, collected_at = %s, updated_at = now() WHERE id = 'DATA-01'",
                     (source["base_date"], source["collected_at"]))
        for j in jobs:  # 수집 이력도 같이 옮긴다(실행한 관리자 정보는 없음)
            conn.execute("""INSERT INTO collection_jobs (id, dataset, status, trigger, created_at, started_at, finished_at, processed_count, base_date,
                                failure_code, kept_existing_data, stats) VALUES (%(id)s, %(dataset)s, %(status)s, %(trigger)s, %(created_at)s, %(started_at)s,
                                %(finished_at)s, %(processed_count)s, %(base_date)s, %(failure_code)s, %(kept_existing_data)s, %(stats)s)
                            ON CONFLICT (id) DO NOTHING""", j | {"stats": psycopg.types.json.Jsonb(j["stats"]) if j["stats"] is not None else None})
    print(f"- DATA-01 혜택: 개발 DB {len(rows)}건을 읽어 복사(이미 있으면 유지), 수집 이력 {len(jobs)}건, 기준일 {source['base_date']}")


def load(steps: list[str]) -> None:
    from pydantic import SecretStr

    from app.collectors import admin_dongs, rent_csv, school_locations, schools, stations, waste
    from app.collectors.neis import NeisClient
    from app.collectors.public_files import describe_local, load_manifest

    with demo_conn() as conn:
        if "benefits" in steps:
            _copy_benefits(conn)
        if "stations" in steps:
            directory = RAW["station"] / "stations" / "20261128T010454Z"
            files = {m.source_id: (m, b) for m, b in load_manifest(directory)}
            r = stations.collect(conn, files["DATA-03"], files["DATA-03-STD"], now=files["DATA-03"][0].downloaded_at)
            print(f"- DATA-03 도시철도: {r.job['processed_count']}건(기준일 {r.job['base_date']})")
        if "waste" in steps:
            source = describe_local(RAW["station"] / "waste" / "생활쓰레기배출정보_부산광역시.csv", "DATA-04", WASTE_DOWNLOAD_URL, WASTE_DOWNLOADED_AT)
            r = waste.collect(conn, source, now=WASTE_DOWNLOADED_AT)
            print(f"- DATA-04 생활쓰레기: 규칙 {r.job['processed_count']}건(기준일 {r.job['base_date']})")
        if "admin_dongs" in steps:
            r = admin_dongs.collect(conn, RAW["school"] / "admin_dongs" / "jscode20261111.zip",
                                    RAW["school"] / "admin_dongs" / "국가데이터처_SGIS 행정구역 통계 및 경계_20250630.zip")
            print(f"- ADM-01·02 행정동: 작업 {r.job['status'] if hasattr(r, 'job') else 'done'}")
        if "schools" in steps:
            saved = json.loads((RAW["school"] / "schools" / "neis_schoolInfo_C10_20261128.json").read_text(encoding="utf-8"))
            pages = {p["pIndex"]: json.dumps(p["body"], ensure_ascii=False).encode("utf-8") for p in saved["pages"]}

            class Replay(NeisClient):
                """저장한 NEIS 원본 응답을 페이지·건수 검사 그대로 읽는다(네트워크 호출 없음)."""

                def _get(self, service, filters, page):
                    return pages[page]

            client = Replay(SecretStr("replay-no-network"), page_size=saved["pSize"])
            r = schools.collect(conn, client, now=NEIS_SAVED_AT)
            print(f"- DATA-05 학교: {r.job['processed_count']}곳(기준일 {r.job['base_date']})")
            link = school_locations.link(conn, RAW["school"] / "schools" / "한국교육시설안전원_초중등학교위치.csv", now=NEIS_SAVED_AT)
            print(f"- DATA-05-LOC 학교 좌표: 작업 {link.job['status']}, 연결 {link.job['processed_count']}곳(기준일 {link.job['base_date']})")
        if "rent_csv" in steps:
            r = rent_csv.collect(conn, RAW["rent"] / "rent" / "아파트(전월세)_실거래가_20261128191317.csv",
                                 RAW["school"] / "admin_dongs" / "jscode20261111.zip", RAW["rent"] / "addresses" / "202610_도로명주소 한글_전체분.zip")
            print(f"- DATA-02-CSV 전월세(내부 검증용): {r.job['processed_count']}건(기준일 {r.job['base_date']})")


def check() -> None:
    with demo_conn() as conn:
        q = lambda s: conn.execute(s).fetchone()  # noqa: E731
        print(f"연결 DB={conn.info.dbname}, 계정={DEMO}")
        print("마이그레이션:", ", ".join(r["version"] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY 1").fetchall()))
        print("혜택:", q("SELECT count(*) AS n, count(*) FILTER (WHERE withdrawn_at IS NULL) AS active FROM benefits"))
        print("역:", q("SELECT count(*) AS n, count(*) FILTER (WHERE coord_status = 'verified') AS verified FROM subway_stations"))
        print("배출 규칙:", q("SELECT count(*) AS rules, count(DISTINCT zone_key) AS zones, count(DISTINCT district_code) AS districts FROM waste_disposal_rules"))
        print("행정동:", q("SELECT count(*) AS n, count(lat) AS with_point FROM admin_dongs"),
              "관계:", q("SELECT count(*) AS n, count(*) FILTER (WHERE ended_at IS NULL) AS active FROM admin_dong_legal_dongs"))
        print("학교:", q("SELECT count(*) AS n, count(lat) AS with_coord FROM schools"))
        print("전월세 CSV:", q("SELECT count(*) AS n FROM apt_rent_csv_transactions"), q("SELECT count(*) FILTER (WHERE status = 'active') AS active_files FROM apt_rent_csv_files"),
              q("SELECT count(*) AS admin_dong_stats FROM apt_rent_csv_stats WHERE scope = 'admin_dong'"))
        print("전월세 API 통계:", q("SELECT count(*) AS n FROM apt_rent_stats"))
        print("출처(수집 완료):", [(r["id"], str(r["base_date"])) for r in conn.execute(
            "SELECT id, base_date FROM data_sources WHERE collected_at IS NOT NULL ORDER BY id").fetchall()])
        print("수집 이력(종류별 최신):", [(r["dataset"], r["status"], r["processed_count"]) for r in conn.execute(
            "SELECT DISTINCT ON (dataset) dataset, status, processed_count FROM collection_jobs ORDER BY dataset, created_at DESC").fetchall()])


def demo_settings(env_file: Path = ENV_DEMO, environ=None):
    """서버가 실제로 쓸 최종 설정을 한 번 확정한다. 환경변수 덮어쓰기는 거부하고, 설정은 env_file만으로 만든다(환경변수 미반영)."""
    from dotenv import dotenv_values
    from pydantic import ValidationError

    from app.config import Settings
    overrides = env_overrides(environ)
    if overrides:
        raise Abort("환경변수로 시연 설정·DB 접속 대상을 덮어쓸 수 없습니다(해제 후 다시 실행): " + ", ".join(overrides))
    if not Path(env_file).exists():
        raise Abort("backend/.env.demo가 없습니다. 먼저 setup을 실행하세요.")

    values = dotenv_values(env_file, encoding="utf-8", interpolate=False)
    if any(value is not None and "${" in value for value in values.values()):
        raise Abort("시연 설정 파일에서는 변수 참조를 사용할 수 없습니다(값은 표시하지 않음).")

    class FileOnlySettings(Settings):
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
            return (init_settings,)

    file_settings = {key.lower(): value for key, value in values.items() if value is not None and key.lower() in Settings.model_fields}
    try:
        s = FileOnlySettings(_env_file=None, **file_settings)
    except ValidationError as exc:  # 오류 원문(input_value)에 접속 문자열이 섞이므로 필드 이름만 쓴다
        fields = sorted({str(e["loc"][0]) if e.get("loc") else "설정 전체" for e in exc.errors(include_input=False, include_context=False)})
        raise Abort("시연 설정 값이 올바르지 않습니다: " + ", ".join(fields) + "(값은 표시하지 않음)") from None
    problems = []
    if s.app_env != "development":
        problems.append("APP_ENV=development가 아님")
    for name, bad in (("CHROMA_HOST", bool(s.chroma_host)), ("CHROMA_PERSIST_DIR", bool(s.chroma_persist_dir)),
                      ("BENEFIT_COLLECTION", bool(s.benefit_collection)),
                      ("GROQ_API_KEY", s.groq_api_key is not None), ("AI_ZERO_RETENTION_CONFIRMED", s.ai_zero_retention_confirmed),
                      ("KAKAO_REST_API_KEY", s.kakao_rest_api_key is not None), ("KAKAO_LOCAL_ENABLED", s.kakao_local_enabled),
                      ("IMAGE_ANALYSIS_ENABLED", s.image_analysis_enabled), ("IMAGE_EXTERNAL_APPROVED", s.image_external_approved),
                      ("ADMIN_ENABLED", s.admin_enabled),
                      ("SCHEDULER_ENABLED", s.scheduler_enabled), ("NEIS_API_KEY", s.neis_api_key is not None),
                      ("DATA_GO_KR_SERVICE_KEY", s.data_go_kr_service_key is not None)):
        if bad:
            problems.append(f"{name}가 설정됨")
    if problems:
        raise Abort("시연 서버를 시작하지 않습니다(시연에서는 꺼야 함): " + ", ".join(problems))
    check_demo_dsn(s.database_url.get_secret_value() if s.database_url else None)
    return s


def local_ocr_settings(s):
    """--local-ocr: 검사를 모두 통과한 설정에서 사진 로컬 판독만 켠다(외부 전송 경로가 없을 때만). 설정 파일은 바꾸지 않는다."""
    from app.ocr import LocalOcr
    if s.groq_api_key is not None or s.image_external_approved or s.ai_zero_retention_confirmed:
        raise Abort("로컬 사진 판독은 외부 AI 설정이 모두 꺼져 있을 때만 켤 수 있습니다.")
    if not LocalOcr(s.ocr_model_dir).available:
        raise Abort("로컬 OCR 모델이 없습니다(README의 OCR 설치 절차).")
    return s.model_copy(update={"image_analysis_enabled": True, "image_local_ocr_enabled": True})


def rule_chat_settings(s):
    """--rule-chat: AI 제공자가 없을 때 상담 의도를 낱말 규칙으로 나눠 동네·혜택·학교 기능에 연결한다(정착 상담은 AI 필요 안내)."""
    if s.groq_api_key is not None:
        raise Abort("규칙 분류는 외부 AI 설정이 없을 때만 켤 수 있습니다.")
    return s.model_copy(update={"chat_rule_intents": True})


def serve(port: int, local_ocr: bool = False, rule_chat: bool = False) -> None:
    if not 1024 <= port <= 65535:
        raise Abort("포트는 1024~65535")
    os.chdir(BACKEND)
    s = demo_settings()
    if local_ocr:
        s = local_ocr_settings(s)
    if rule_chat:
        s = rule_chat_settings(s)
    url = s.database_url.get_secret_value()
    with demo_conn(url=url, read_only=True) as conn:  # 서버와 같은 설정 값으로 실제 대상(DB·계정·비슈퍼유저) 읽기 전용 확인
        db = conn.info.dbname
    del url
    from app.main import create_app
    app = create_app(s)  # 확인한 설정 객체 그대로 서버에 넘긴다(다시 읽지 않음)
    print(f"시연 서버: http://127.0.0.1:{port} 연결 DB={db}, 계정={DEMO}, APP_ENV={s.app_env}, "
          f"전월세 CSV(내부 검증용)={'사용' if s.rent_csv_internal_enabled else '안 씀'}; "
          "Chroma·카카오 REST·Groq·VLM·관리자·예약 수집·혜택 RAG 꺼짐; "
          f"사진 로컬 판독(외부 전송 없음)={'켬' if s.image_local_ocr_enabled else '끔'}, "
          f"상담 규칙 분류(AI 없음)={'켬' if s.chat_rule_intents else '끔'}", flush=True)
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=port, workers=1, reload=False)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python scripts/demo.py")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup")
    sub.add_parser("migrate")
    load_p = sub.add_parser("load")
    load_p.add_argument("--only", default="benefits,stations,waste,admin_dongs,schools,rent_csv")
    sub.add_parser("check")
    serve_p = sub.add_parser("serve")
    serve_p.add_argument("--port", type=int, default=8000)
    serve_p.add_argument("--local-ocr", action="store_true", help="사진을 이 컴퓨터 안에서만 OCR로 읽는다(외부 전송 없음)")
    serve_p.add_argument("--rule-chat", action="store_true", help="AI 없이 상담 의도를 낱말 규칙으로 나눠 동네·혜택·학교에 연결한다")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.command == "setup":
            setup()
        elif args.command == "migrate":
            migrate()
        elif args.command == "load":
            load([s.strip() for s in args.only.split(",") if s.strip()])
        elif args.command == "check":
            check()
        else:
            serve(args.port, args.local_ocr, args.rule_chat)
    except Abort as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return 2
    except psycopg.Error as exc:
        # 오류 원문에 접속 정보가 섞일 수 있어 종류만 출력한다.
        print(f"DB 오류({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
