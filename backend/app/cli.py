"""운영 보조 명령. 비밀번호는 인자·환경변수가 아니라 터미널 입력(getpass)으로만 받는다.

python -m app.cli create-admin --username <아이디>
python -m app.cli models download                  # 로컬 임베딩 모델(고정 revision) 내려받기
python -m app.cli collect documents                # DATA-07 정착 안내 문서와 법제처 보충 자료 수집
python -m app.cli index documents [--force]        # 문서를 새 컬렉션에 색인하고 확인되면 검색 대상으로 전환
python -m app.cli index benefits                   # DATA-01 혜택 원문을 새 혜택 전용 컬렉션에 색인(자동 전환 없음, DB 읽기 전용)
python -m app.cli collect benefits [--dry-run]     # DATA-01 수집(반복 실행 가능). --dry-run은 DB에 쓰지 않고 건수만 보여 준다.
"""
import argparse
import getpass
import re
import sys
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from app.collectors import CollectError, benefits
from app.collectors.odcloud import OdcloudClient
from app.config import get_settings
from app.middleware import configure_logging
from app.repositories import AdminAccountRepository
from app.security import MIN_PASSWORD_LENGTH, hash_password

_USERNAME = re.compile(r"^[a-z0-9_.-]{3,50}$")


def create_admin(username: str) -> int:
    if not _USERNAME.match(username):
        print("아이디는 영문 소문자·숫자·_.- 3~50자여야 합니다.", file=sys.stderr)
        return 2
    password = getpass.getpass(f"비밀번호({MIN_PASSWORD_LENGTH}자 이상): ")
    if password != getpass.getpass("비밀번호 확인: "):
        print("비밀번호가 일치하지 않습니다.", file=sys.stderr)
        return 2
    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), row_factory=dict_row) as conn:
            AdminAccountRepository(conn).create(username, password_hash)
    except psycopg.errors.UniqueViolation:
        print("이미 있는 아이디입니다.", file=sys.stderr)
        return 1
    except psycopg.OperationalError:
        print("PostgreSQL에 연결하지 못했습니다.", file=sys.stderr)
        return 1
    print("관리자 계정을 만들었습니다(비밀번호는 해시로만 저장).")
    return 0


FAILURE_HELP = {
    "AUTH_FAILED": "인증키와 활용신청 상태를 확인해 주세요. ",
    "AUTH_KEY_INVALID": "DATA_GO_KR_SERVICE_KEY 값의 형식을 확인해 주세요. ",
    "ALREADY_RUNNING": "같은 수집이 이미 실행 중입니다. ",
    "SOURCE_CHANGED": "수집하는 동안 전체 건수가 바뀌었습니다. 잠시 뒤 다시 실행해 주세요. ",
    "SOURCE_PARTIAL": "일부 페이지나 행이 빠졌거나 중복됐습니다. ",
    "SOURCE_INCOMPLETE": "목록·상세·지원조건이 서로 맞지 않거나 항목이 빠졌습니다. ",
    "SOURCE_BAD_TYPE": "원천 항목의 자료형이 공식 명세와 다릅니다. ",
    "SUSPICIOUS_DROP": "새 결과가 기존 건수의 절반보다 적어 반영하지 않았습니다. ",
}
STAT_LABELS = {
    "fetched": "조회한 원본", "busan": "부산 소관", "valid": "정제 성공", "invalid": "정제 실패", "duplicates": "중복 제외",
    "held_agencies": "소관 판별 보류(미적재)",
    "inserted": "신규 적재", "updated": "갱신", "unchanged": "변경 없음", "conflicts": "ID 충돌(미적재)", "withdrawn": "제공 종료 표시",
}


def _print_extracted(extracted: benefits.Extracted, stats: dict[str, int]) -> None:
    for key, label in STAT_LABELS.items():
        if key in stats:
            print(f"  {label}: {stats[key]}건")
    for label, counter in (
        ("정제 실패 사유", extracted.invalid_reasons), ("소관기관유형", extracted.agency_types),
        ("사용자구분", extracted.user_types), ("소관 판별 보류 기관", extracted.held_agencies),
    ):
        if counter:
            print(f"  {label}: " + ", ".join(f"{name}({count})" for name, count in counter.most_common(30)))


def collect_benefits(dry_run: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.data_go_kr_service_key is None:
        print("DATA_GO_KR_SERVICE_KEY가 설정되지 않았습니다. backend/.env에 공공데이터포털 일반 인증키를 넣어 주세요.", file=sys.stderr)
        return 2
    if settings.database_url is None and not dry_run:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        client = OdcloudClient(settings.data_go_kr_service_key)
        if dry_run:
            extracted = benefits.extract(client, dict.fromkeys(benefits.DISTRICTS, ""), datetime.now(benefits.KST).date())
            print("수집 확인(저장하지 않음)")
            _print_extracted(extracted, extracted.stats)
            return 0
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = benefits.collect(conn, client)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        print(f"수집 실패: {exc.code}{counts}. {FAILURE_HELP.get(exc.code, '')}기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # 연결 문자열이 섞일 수 있어 오류 원문을 출력하지 않는다.
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. DB 실행 상태와 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    print(f"수집 완료(수집일 {result.job['base_date']})")
    _print_extracted(result.extracted, result.stats)
    return 0


def collect_documents() -> int:
    import httpx

    from app.collectors import documents

    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with httpx.Client(timeout=30) as http, psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = documents.collect(conn, documents.Fetcher(http))
    except CollectError as exc:
        print(f"수집 실패: {exc.code}. 기존 문서는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다.", file=sys.stderr)
        return 1
    for item in result.fetched:
        print(f"  {item.source_id} | {item.page.region} | {item.page.title} | {item.license} | 기준일 {item.base_date or '미확인'} | {item.page.url}")
    for page_id, reason in result.rejected.items():
        print(f"  제외 {page_id}: {reason}")
    print("수집 완료: " + ", ".join(f"{k}={v}" for k, v in result.stats.items()))
    return 0


def index_documents(force: bool) -> int:
    from datetime import datetime as now_type

    from app import rag_index
    from app.collectors.benefits import KST
    from app.embeddings import E5Embedder, EmbeddingUnavailable
    from app.vector_store import VectorStoreIncompatible, VectorStoreUnavailable, connect_chroma

    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        client = connect_chroma(host=settings.chroma_host, port=settings.chroma_port, persist_dir=settings.chroma_persist_dir)
        if client is None:
            print("ChromaDB가 설정되지 않았습니다.", file=sys.stderr)
            return 2
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = rag_index.build_index(conn, client, E5Embedder(settings.embedding_dir), now=now_type.now(KST), force=force)
    except (EmbeddingUnavailable, VectorStoreIncompatible, VectorStoreUnavailable, rag_index.IndexBuildError, psycopg.Error) as exc:
        detail = "" if isinstance(exc, psycopg.Error) else f": {exc}"
        print(f"색인 실패({type(exc).__name__}{detail}). 검색 대상은 바뀌지 않았습니다.", file=sys.stderr)
        return 1
    state = "변경 없음(기존 색인 사용)" if result.reused else "새 색인 활성화"
    print(f"{state}: 컬렉션 {result.collection}, 문서 {result.documents}건, 조각 {result.chunks}개, {result.dimension}차원, 최장 {result.max_tokens}토큰")
    return 0


def index_benefits() -> int:
    """혜택 근거 검색용 새 컬렉션을 만든다. DB는 읽기 전용으로 열고, 정착 상담 색인·다른 컬렉션은 바꾸지 않는다.
    쓰려면 출력된 이름을 BENEFIT_COLLECTION에 넣는다(사람이 확인한 뒤)."""
    from datetime import datetime as now_type

    from app import benefit_rag
    from app.collectors.benefits import KST
    from app.embeddings import E5Embedder, EmbeddingUnavailable
    from app.vector_store import VectorStoreIncompatible, VectorStoreUnavailable, connect_chroma

    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        client = connect_chroma(host=settings.chroma_host, port=settings.chroma_port, persist_dir=settings.chroma_persist_dir)
        if client is None:
            print("ChromaDB가 설정되지 않았습니다.", file=sys.stderr)
            return 2
        with psycopg.connect(
            settings.database_url.get_secret_value(), row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
            options="-c default_transaction_read_only=on",
        ) as conn:
            name, chunks = benefit_rag.build_index(conn, client, E5Embedder(settings.embedding_dir), now=now_type.now(KST))
    except (EmbeddingUnavailable, VectorStoreIncompatible, VectorStoreUnavailable, RuntimeError, psycopg.Error) as exc:
        print(f"혜택 색인 실패({type(exc).__name__}). 기존 컬렉션은 바뀌지 않았습니다.", file=sys.stderr)
        return 1
    print(f"새 혜택 컬렉션 {name}, 조각 {chunks}개. 사용하려면 BENEFIT_COLLECTION={name} 으로 설정하세요(자동 전환 없음).")
    return 0


def download_models() -> int:
    from app import embeddings

    settings = get_settings()
    try:
        path = embeddings.download(settings.embedding_dir)
    except Exception as exc:  # noqa: BLE001 - 네트워크·디스크 오류
        print(f"모델 내려받기 실패({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"모델 준비 완료: {embeddings.MODEL_ID} ({path})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="관리자 계정 생성")
    admin.add_argument("--username", required=True)
    collect = sub.add_parser("collect", help="공공데이터 수집")
    collect.add_argument("dataset", choices=["benefits", "documents"])
    collect.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    index = sub.add_parser("index", help="벡터 색인")
    index.add_argument("dataset", choices=["documents", "benefits"])
    index.add_argument("--force", action="store_true", help="내용이 같아도 새 컬렉션에 다시 만든다")
    models = sub.add_parser("models", help="로컬 모델")
    models.add_argument("action", choices=["download"])
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # 콘솔이 표시하지 못하는 문자 때문에 실패하지 않게 한다.
    if args.command == "create-admin":
        return create_admin(args.username)
    if args.command == "collect":
        return collect_benefits(args.dry_run) if args.dataset == "benefits" else collect_documents()
    if args.command == "index":
        return index_documents(args.force) if args.dataset == "documents" else index_benefits()
    if args.command == "models":
        return download_models()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
