"""운영 보조 명령. 비밀번호는 인자·환경변수가 아니라 터미널 입력(getpass)으로만 받는다.

python -m app.cli create-admin --username <아이디>
python -m app.cli collect benefits [--dry-run]     # DATA-01 수집(반복 실행 가능). --dry-run은 DB에 쓰지 않고 건수만 보여 준다.
python -m app.cli collect schools [--dry-run]      # DATA-05 NEIS 학교기본정보(부산광역시교육청) 수집. NEIS_API_KEY 필요.
python -m app.cli collect school-locations --file <CSV> [--dry-run]  # 전국초중등학교위치표준데이터로 학교 좌표 연결(학교 수집 뒤)
python -m app.cli collect admin-dongs --file <jscodeYYYYMMDD.zip> [--sgis <SGIS 경계 zip>] [--dry-run]  # 부산 행정동·관할 법정동·대표 좌표
"""
import argparse
import getpass
import re
import sys
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.collectors import CollectError, admin_dongs, benefits, school_locations, schools
from app.collectors.neis import NeisClient
from app.collectors.odcloud import OdcloudClient
from app.config import get_settings
from app.middleware import configure_logging
from app.repositories import AdminAccountRepository, SchoolRepository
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
    "SOURCE_MISSING_EXISTING": "저장된 항목이 새 원천에 없어(설명되지 않은 누락) 반영하지 않았습니다. 폐교 등은 공식 근거로 따로 처리해야 합니다. ",
    "SOURCE_FORMAT": "원천 파일의 형식(헤더·열 수·인코딩)이 예상과 다릅니다. ",
    "SCHOOLS_NOT_COLLECTED": "학교 기본정보(collect schools)를 먼저 수집해 주세요. ",
    "SOURCE_REGION_MISMATCH": "부산광역시교육청 학교에 다른 시·도 주소가 있어 반영하지 않았습니다(원천 확인 필요). ",
    "SOURCE_CHANGED": "작업 도중 원천이나 저장된 학교 주소가 바뀌었습니다. 잠시 뒤 다시 실행해 주세요. ",
    "SOURCE_EMPTY": "원천이 빈 결과를 돌려주었습니다. ",
    "SOURCE_QUOTA": "원천의 호출 한도를 넘었습니다. 나중에 다시 실행해 주세요. ",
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


SCHOOL_STAT_LABELS = {
    "fetched": "조회한 원본", "busan": "부산광역시교육청", "other_office": "다른 교육청(제외)", "held_no_code": "학교 코드 없음(미적재)",
    "valid": "정제 성공", "invalid": "정제 실패", "no_address": "주소 미확인(저장)", "no_district": "구·군 미확인",
    "planned": "개교 예정(설립일 미래)", "no_website": "홈페이지 미확인",
    "no_base_date": "원천 수정일 미확인",
    "inserted": "신규 적재", "updated": "갱신", "unchanged": "변경 없음", "conflicts": "ID 충돌(미적재)",
}


def _print_schools(extracted: schools.Extracted, stats: dict[str, int]) -> None:
    for key, label in SCHOOL_STAT_LABELS.items():
        if key in stats:
            print(f"  {label}: {stats[key]}건")
    for label, counter in (("정제 실패 사유", extracted.invalid_reasons), ("학교급", extracted.levels), ("학교종류(원문)", extracted.kinds)):
        if counter:
            print(f"  {label}: " + ", ".join(f"{name}({count})" for name, count in counter.most_common(30)))
    for held in extracted.held:  # 임의 ID를 만들지 않고 제외한 행의 근거(공개 학교 정보)
        print(f"  미적재({held.reason}): {held.name} · {held.kind} · 설립일 {held.founded_on or '미확인'}")


def collect_schools(dry_run: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.app_env == "production":
        # 운영 차단: DATA-05 잔여 결함(반복 연결의 누적 좌표 이동·공백 없는 타 지역 주소 검증)이 해결·독립 재검증되기 전에는 운영 DB에 쓰지 않는다.
        print("운영 환경에서는 학교 수집·좌표 연결을 실행하지 않습니다(DATA-05 잔여 결함 해결 전 차단).", file=sys.stderr)
        return 2
    if settings.neis_api_key is None:
        print("NEIS_API_KEY가 설정되지 않았습니다. 인증키 없이는 샘플 5건만 나오므로 수집하지 않습니다. backend/.env에 넣어 주세요.", file=sys.stderr)
        return 2
    if settings.database_url is None and not dry_run:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        client = NeisClient(settings.neis_api_key)
        if dry_run:
            extracted = schools.extract(client, {}, datetime.now(schools.KST).date())
            print("수집 확인(저장하지 않음)")
            _print_schools(extracted, extracted.stats)
            return 0
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = schools.collect(conn, client)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        print(f"수집 실패: {exc.code}{counts}. {FAILURE_HELP.get(exc.code, '')}기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # 연결 문자열이 섞일 수 있어 오류 원문을 출력하지 않는다.
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. DB 실행 상태와 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    print(f"수집 완료(수집일 {result.job['base_date']})")
    _print_schools(result.extracted, result.stats)
    return 0


def collect_school_locations(file: str, dry_run: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.app_env == "production":
        # 운영 차단: DATA-05 잔여 결함(반복 연결의 누적 좌표 이동·공백 없는 타 지역 주소 검증)이 해결·독립 재검증되기 전에는 운영 DB에 쓰지 않는다.
        print("운영 환경에서는 학교 수집·좌표 연결을 실행하지 않습니다(DATA-05 잔여 결함 해결 전 차단).", file=sys.stderr)
        return 2
    path = Path(file)
    if not path.is_file():
        print("위치 파일을 찾지 못했습니다.", file=sys.stderr)
        return 2
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        if dry_run:
            text, digest = school_locations.read_text(path)
            parsed = school_locations.parse(text, digest)
            with psycopg.connect(settings.database_url.get_secret_value(), row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s) as conn:
                found = SchoolRepository(conn).active_for_location(schools.SOURCE_ID)
            matched = school_locations.match(found, parsed.rows, datetime.now(schools.KST).date())
            print(f"연결 확인(저장하지 않음, 파일 SHA-256 {digest})")
            _print_locations(parsed.stats, len(found), matched)
            return 0
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = school_locations.link(conn, path)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        print(f"좌표 연결 실패: {exc.code}{counts}. {FAILURE_HELP.get(exc.code, '')}기존 좌표는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 연결하지 못했습니다. DB 실행 상태와 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    print(f"좌표 연결 완료(파일 SHA-256 {result.parsed.sha256})")
    _print_locations(result.parsed.stats, result.stats["schools"], result.matched)
    for key in ("linked_new", "linked_updated", "linked_unchanged", "held_coordinate_jump"):
        print(f"  {key}: {result.stats[key]}건")
    return 0


def _print_locations(file_stats: dict[str, int], school_count: int, matched) -> None:
    print("  위치 파일: " + ", ".join(f"{k}={v}" for k, v in file_stats.items()))
    print(f"  NEIS 학교 {school_count}곳 중 좌표 연결 {len(matched.links)}곳, 미연결 {len(matched.unlinked)}곳")
    if matched.reasons:
        print("  미연결 사유: " + ", ".join(f"{k}({v})" for k, v in matched.reasons.most_common()))


def collect_admin_dongs(file: str, sgis: str | None, dry_run: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    js, bnd = Path(file), Path(sgis) if sgis else None
    if not js.is_file() or (bnd is not None and not bnd.is_file()):
        print("원천 파일을 찾지 못했습니다.", file=sys.stderr)
        return 2
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row,
                             connect_timeout=settings.db_connect_timeout_s) as conn:
            if dry_run:
                districts = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
                codes = admin_dongs.parse_jscode(js.read_bytes(), districts)
                located = admin_dongs.locate(codes, admin_dongs.parse_sgis(bnd)) if bnd else None
                print("확인(저장하지 않음)")
                stats, relation = codes.stats, codes.relation
                print(f"  행정동 {stats['busan_admin_dongs']}곳, 관할 관계 {stats['links']}건, 여러 행정동에 걸친 법정동 {stats['legal_dongs_shared']}곳")
                print("  관계 유형: " + ", ".join(f"{k}({v})" for k, v in sorted(relation.items())))
                if located:
                    print(f"  경계 연결 {len(located.points)}곳, 미연결 행정동 {len(located.unmatched_admin)}곳, 미사용 경계 {len(located.unmatched_sgis)}곳")
                return 0
            result = admin_dongs.collect(conn, js, bnd)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        print(f"행정동 수집 실패: {exc.code}{counts}. {FAILURE_HELP.get(exc.code, '')}기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    s = result.stats
    print(f"행정동 수집 완료: 신규 {s['inserted']}·갱신 {s['updated']}, 대표 좌표 {s['located']}곳(미확보 {s['unlocated']}), 관할 관계 {s['links']}건(종료 {s['links_ended']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="관리자 계정 생성")
    admin.add_argument("--username", required=True)
    collect = sub.add_parser("collect", help="공공데이터 수집")
    collect.add_argument("dataset", choices=["benefits", "schools", "school-locations", "admin-dongs"])
    collect.add_argument("--file", help="school-locations: 위치 CSV, admin-dongs: 행정안전부 jscode ZIP")
    collect.add_argument("--sgis", help="admin-dongs: SGIS 행정구역 경계 ZIP(없으면 대표 좌표 없이 코드·관계만)")
    collect.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # 콘솔이 표시하지 못하는 문자 때문에 실패하지 않게 한다.
    if args.command == "create-admin":
        return create_admin(args.username)
    if args.command == "collect":
        if args.dataset == "admin-dongs":
            if not args.file:
                parser.error("admin-dongs에는 --file이 필요합니다.")
            return collect_admin_dongs(args.file, args.sgis, args.dry_run)
        if args.dataset == "school-locations":
            if not args.file:
                parser.error("school-locations에는 --file이 필요합니다.")
            return collect_school_locations(args.file, args.dry_run)
        return collect_schools(args.dry_run) if args.dataset == "schools" else collect_benefits(args.dry_run)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
