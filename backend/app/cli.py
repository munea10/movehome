"""운영 보조 명령. 비밀번호는 인자·환경변수가 아니라 터미널 입력(getpass)으로만 받는다.

python -m app.cli create-admin --username <아이디>
python -m app.cli models download                  # 로컬 임베딩 모델(고정 revision) 내려받기
python -m app.cli models download-ocr              # 로컬 OCR 한국어 인식 모델(SHA-256 고정) 내려받기
python -m app.cli collect documents                # DATA-07 정착 안내 문서와 법제처 보충 자료 수집
python -m app.cli index documents [--force]        # 문서를 새 컬렉션에 색인하고 확인되면 검색 대상으로 전환
python -m app.cli index benefits                   # DATA-01 혜택 원문을 새 혜택 전용 컬렉션에 색인(자동 전환 없음, DB 읽기 전용)
python -m app.cli collect benefits [--dry-run]     # DATA-01 수집(반복 실행 가능). --dry-run은 DB에 쓰지 않고 건수만 보여 준다.
python -m app.cli fetch stations                   # DATA-03 공식 파일 2개 내려받기(data/raw/stations/<시각>/, DB 변경 없음)
python -m app.cli collect stations [--source-dir DIR] [--dry-run]
python -m app.cli collect waste --file CSV --downloaded-at ISO시각 [--base-date YYYY-MM-DD] [--dry-run]   # DATA-04(수동 다운로드 파일)
python -m app.cli query stations-nearest --lat 35.15 --lng 129.06 [--limit 3] [--include-extended]
python -m app.cli query waste-coverage | waste-rules --district 해운대구 [--type food] [--area 우동]
python -m app.cli collect rent --plan              # DATA-02 예상 호출 수만 계산(외부 호출 없음)
python -m app.cli collect rent [--dry-run] [--districts 26110,26140] [--months 1]   # DATA-02 수집(기본 16개 구·군 × 최근 12개월)
python -m app.cli collect rent-csv --file <CSV> --codes <jscodeYYYYMMDD.zip> [--addresses <YYYYMM_도로명주소 한글_전체분.zip>] [--dry-run]
    # DATA-02 대체(내부 개발·검증용): 실거래가 공개시스템 CSV + 행정동 연결. Open API 수집을 대신하지 않는다.
python -m app.cli collect schools [--dry-run]      # DATA-05 NEIS 학교기본정보(부산광역시교육청) 수집. NEIS_API_KEY 필요.
python -m app.cli collect school-locations --file <CSV> [--dry-run]  # 전국초중등학교위치표준데이터로 학교 좌표 연결(학교 수집 뒤)
python -m app.cli collect admin-dongs --file <jscodeYYYYMMDD.zip> [--sgis <SGIS 경계 zip>] [--dry-run]  # 부산 행정동·관할 법정동·대표 좌표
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

from app.collectors import CollectError, benefits, rent, rent_csv
from app.collectors.rtms import RtmsClient
from app.repositories import AdminAccountRepository, RentRepository
from app.schemas import DISTRICTS
from pathlib import Path

from app.collectors import CollectError, admin_dongs, benefits, school_locations, schools
from app.collectors.neis import NeisClient
from app.repositories import AdminAccountRepository, SchoolRepository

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
    "AUTH_DENIED": "이 API의 활용신청 승인 여부를 공공데이터포털 마이페이지에서 확인해 주세요. ",
    "AUTH_EXPIRED": "인증키 활용기간이 끝났습니다. 공공데이터포털에서 연장 신청해 주세요. ",
    "SOURCE_QUOTA": "호출 한도를 넘었습니다. 다음 날 다시 실행해 주세요. ",
    "SOURCE_UNAVAILABLE": "제공 기관 응답 오류가 반복됐습니다. 잠시 뒤 다시 실행해 주세요. ",
    "INVALID_SCOPE": "구·군 코드나 개월 수가 범위를 벗어났습니다. ",
    "AUTH_ORIGIN_DENIED": "등록되지 않은 도메인·IP입니다. 공공데이터포털 활용신청 정보를 확인해 주세요. ",
    "SOURCE_NO_DATA_CONFLICT": "거래가 저장돼 있던 달이 No Data(03)로 응답해 반영하지 않았습니다. ",
    "AUTH_KEY_INVALID": "DATA_GO_KR_SERVICE_KEY 값의 형식을 확인해 주세요. ",
    "ALREADY_RUNNING": "같은 수집이 이미 실행 중입니다. ",
    "SOURCE_CHANGED": "수집하는 동안 원천(전체 건수·내용)이나 저장된 학교 주소가 바뀌었습니다. 잠시 뒤 다시 실행해 주세요. ",
    "SOURCE_PARTIAL": "일부 페이지나 행이 빠졌거나 중복됐습니다. ",
    "SOURCE_INCOMPLETE": "목록·상세·지원조건이 서로 맞지 않거나 항목이 빠졌습니다. ",
    "SOURCE_BAD_TYPE": "원천 항목의 자료형이 공식 명세와 다릅니다. ",
    "SUSPICIOUS_DROP": "새 결과가 기존 건수의 절반보다 적어 반영하지 않았습니다. ",
    # DATA-05 학교·좌표·행정동(feature/public-data-school-map)
    "SOURCE_MISSING_EXISTING": "저장된 항목이 새 원천에 없어(설명되지 않은 누락) 반영하지 않았습니다. 폐교 등은 공식 근거로 따로 처리해야 합니다. ",
    "SOURCE_FORMAT": "원천 파일의 형식(헤더·열 수·인코딩)이 예상과 다릅니다. ",
    "SCHOOLS_NOT_COLLECTED": "학교 기본정보(collect schools)를 먼저 수집해 주세요. ",
    "SOURCE_REGION_MISMATCH": "부산광역시교육청 학교에 다른 시·도 주소가 있어 반영하지 않았습니다(원천 확인 필요). ",
    "SOURCE_EMPTY": "원천이 빈 결과를 돌려주었습니다. ",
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
    for key in ("linked_new", "linked_updated", "linked_unchanged", "held_coordinate_jump", "held_missing_anchor"):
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


RENT_LABELS = {
    "partitions": "수집 단위(구·군×월)", "empty_partitions": "거래 없음 단위(정상 0건)", "no_data_code_partitions": "No Data(03) 단위", "pages": "페이지", "api_calls": "API 호출(재시도 포함)",
    "fetched": "원천 행", "valid": "정제 성공", "invalid": "형식 오류(미적재)", "identical_rows": "같은 값 거래(모두 보존)",
    "new_partitions": "새 단위", "replaced_partitions": "바뀐 단위", "unchanged_partitions": "변경 없음 단위",
    "inserted_rows": "적재 행", "deleted_rows": "교체로 지운 이전 행", "stat_rows": "통계 행", "window_transactions": "12개월 창 거래",
    "missing_partitions": "창 안 미수집 단위",
}

# 구·군 코드(0002 참조 데이터와 같은 값). 계획 계산은 DB 없이도 동작해야 하므로 여기에도 둔다(테스트로 0002와 대조).
DISTRICT_CODES = {
    "중구": "26110", "서구": "26140", "동구": "26170", "영도구": "26200", "부산진구": "26230", "동래구": "26260", "남구": "26290",
    "북구": "26320", "해운대구": "26350", "사하구": "26380", "금정구": "26410", "강서구": "26440", "연제구": "26470", "수영구": "26500",
    "사상구": "26530", "기장군": "26710",
}
assert set(DISTRICT_CODES) == set(DISTRICTS)


def _parse_districts(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return sorted({c.strip() for c in value.split(",") if c.strip()})


def _print_rent(stats: dict[str, int], extracted: "rent.Extracted") -> None:
    for key, label in RENT_LABELS.items():
        if key in stats:
            print(f"  {label}: {stats[key]}")
    for label, counter in (("형식 오류 사유", extracted.invalid_reasons), ("인식하지 못한 선택 항목", extracted.notes)):
        if counter:
            print(f"  {label}: " + ", ".join(f"{name}({count})" for name, count in counter.most_common(20)))


def collect_rent(dry_run: bool, plan_only: bool, districts: list[str] | None, months: int) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    known = set(DISTRICT_CODES.values())
    if districts is not None and (not districts or set(districts) - known):
        print("--districts는 부산 구·군 법정동코드 앞 5자리(예: 26110)를 쉼표로 구분해 주세요.", file=sys.stderr)
        return 2
    if not 1 <= months <= rent.WINDOW_MONTHS:
        print(f"--months는 1~{rent.WINDOW_MONTHS} 사이여야 합니다.", file=sys.stderr)
        return 2
    targets = districts or sorted(known)
    month_list = rent.window(datetime.now(rent.KST).date(), months)
    if plan_only:
        previous: dict = {}
        if settings.database_url is not None:
            try:
                with psycopg.connect(settings.database_url.get_secret_value(), row_factory=dict_row,
                                     connect_timeout=settings.db_connect_timeout_s) as conn:
                    counts = RentRepository(conn).partition_counts()
                previous = {k: v for k, v in counts.items() if k[0] in targets and k[1] in month_list}
            except psycopg.Error:
                previous = {}  # 표가 없거나(마이그레이션 전) 연결 실패: 최소 호출 수로만 계산한다.
        est = rent.plan(len(targets), len(month_list), previous)
        print(f"수집 계획(호출하지 않음): 구·군 {len(targets)}개 × {len(month_list)}개월 "
              f"({month_list[0]:%Y-%m}~{month_list[-1]:%Y-%m}), 페이지당 1,000행")
        print(f"  수집 단위 {est['partitions']}개, 최소 호출 {est['min_calls']}회, 예상 호출 {est['estimated_calls']}회"
              f"(이전 건수 {'반영' if previous else '없음'}), 재시도 최대 포함 {est['max_calls_with_retries']}회")
        return 0
    if settings.data_go_kr_service_key is None:
        print("DATA_GO_KR_SERVICE_KEY가 설정되지 않았습니다. backend/.env에 공공데이터포털 일반 인증키를 넣어 주세요.", file=sys.stderr)
        return 2
    if settings.database_url is None and not dry_run:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    client = None
    try:
        client = RtmsClient(settings.data_go_kr_service_key)
        if dry_run:
            extracted = rent.extract(client, targets, month_list, datetime.now(rent.KST))
            print("수집 확인(저장하지 않음)")
            _print_rent(extracted.stats, extracted)
            return 0
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
        ) as conn:
            result = rent.collect(conn, client, districts=districts, months=months)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        calls = f" API 호출 {client.calls}회." if client is not None else ""
        print(f"수집 실패: {exc.code}{counts}.{calls} {FAILURE_HELP.get(exc.code, '')}기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. DB 실행 상태와 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    print(f"수집 완료(수집일 {result.job['base_date']})")
    _print_rent(result.stats, result.extracted)
    return 0


def collect_rent_csv(file: str | None, codes: str | None, addresses: str | None, dry_run: bool) -> int:
    from collections import Counter
    from pathlib import Path

    settings = get_settings()
    configure_logging(settings.log_level)
    paths = [Path(p) for p in (file, codes) if p] + ([Path(addresses)] if addresses else [])
    if not file or not codes or not all(p.is_file() for p in paths):
        print("--file(CSV)과 --codes(jscode ZIP)가 필요하고 파일이 있어야 합니다.", file=sys.stderr)
        return 2
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True, row_factory=dict_row,
                             connect_timeout=settings.db_connect_timeout_s) as conn:
            if dry_run:
                districts = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
                code_set = rent_csv.load_codes(Path(codes))
                index = rent_csv.load_addresses(Path(addresses), code_set) if addresses else None
                parsed = rent_csv.parse_csv(Path(file), districts, code_set)
                reasons = Counter(rent_csv.link(r, code_set, index)[2] or "linked" for r in parsed.rows)
                print(f"확인(저장하지 않음): {parsed.stats}, 기간 {parsed.period[0]}~{parsed.period[1]}")
                print("  행정동 연결: " + ", ".join(f"{k}({v})" for k, v in reasons.most_common()))
                return 0
            result = rent_csv.collect(conn, Path(file), Path(codes), Path(addresses) if addresses else None)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in exc.stats.items())})" if exc.stats else ""
        print(f"CSV 수집 실패: {exc.code}{counts}. 기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1
    s = result.stats
    if s.get("unchanged_file"):
        print("같은 파일이 이미 활성 스냅숏입니다(변경 없음).")
        return 0
    print(f"CSV 수집 완료: {s['inserted_rows']}건 저장, 행정동 연결 {s['linked']}건·미확정 {s['unresolved']}건, 통계 {s['stat_rows']}행")
    return 0


# ── DATA-03·04 공개 파일 수집 ────────────────────────────────────────────────────────────────

FILE_FAILURE_HELP = {
    "SOURCE_ACCESS_DENIED": "공식 다운로드 주소가 접근을 막았습니다(우회하지 않음). 공식 화면에서 직접 내려받아 --file로 넣어 주세요. ",
    "SOURCE_NOT_DIRECT": "포털에 직접 파일이 없고 제공기관 사이트에서만 받을 수 있습니다. ",
    "SOURCE_UNAVAILABLE": "원천 서버에 연결하지 못했습니다. ",
    "SOURCE_ENCODING": "UTF-8·CP949가 아닌 파일입니다. ",
    "SOURCE_FORMAT": "필수 헤더가 없거나 파일 형식이 다릅니다. ",
    "SOURCE_INVALID": "필수 항목 오류·불일치 행이 있습니다(허용 오차 없음). ",
    "SOURCE_PARTIAL": "열이 빠지거나 남는 손상 행이 있습니다. ",
    "REGION_CODE_MISMATCH": "개방자치단체코드와 시군구명이 맞지 않는 행이 있습니다. ",
    "RECORD_ID_CONFLICT": "같은 관리번호가 다른 관리구역에 쓰였거나 관리번호가 충돌합니다. ",
    "SOURCE_NO_BUSAN": "부산광역시 행이 없습니다. ",
    "COORD_LINK_LOW": "역 좌표를 연결한 비율이 기준보다 낮습니다(표준데이터 형식 변경 의심). ",
    "SUSPICIOUS_DROP": "새 결과가 기존 건수의 절반보다 적어 반영하지 않았습니다. ",
    "SOURCE_MISSING_EXISTING": "저장된 역·규칙 중 새 파일에 없는 항목이 있습니다(누락만으로 삭제하지 않음). 공식 폐지 근거를 확인해 주세요. ",
    "DELETE_REGION_MISMATCH": "삭제(D) 관리번호의 저장 규칙이 다른 구·군에 있습니다. ",
    "SOURCE_CHANGED": "보관한 원천 파일의 해시가 기록과 다릅니다. ",
    "ALREADY_RUNNING": "같은 수집이 이미 실행 중입니다. ",
}


def _connect(settings, autocommit: bool = True) -> psycopg.Connection:
    return psycopg.connect(
        settings.database_url.get_secret_value(), autocommit=autocommit, row_factory=dict_row, connect_timeout=settings.db_connect_timeout_s,
    )


def _print_stats(stats: dict) -> None:
    for key in sorted(stats):
        print(f"  {key}: {stats[key]}")


def _print_files(files) -> None:
    for meta in files:
        print(f"- {meta.source_id} {meta.file_name}")
        print(f"  다운로드 URL: {meta.download_url}")
        print(f"  SHA-256: {meta.sha256} · 크기 {meta.size_bytes:,} B · 원천 기준일 {meta.source_base_date} · 받은 시각 {meta.downloaded_at.isoformat()}")


def fetch_stations() -> int:
    from app.collectors import public_files, stations

    try:
        btc = public_files.download_portal_file(stations.SOURCE_ID, *stations.BTC_PORTAL)
        std = public_files.download_url(stations.STD_SOURCE_ID, stations.STD_URL, referer=stations.STD_REFERER)
    except CollectError as exc:
        print(f"내려받기 실패: {exc.code}. {FILE_FAILURE_HELP.get(exc.code, '')}", file=sys.stderr)
        return 1
    target = public_files.save(stations.DATASET, [btc, std])
    print(f"원천 파일 저장: {target}")
    _print_files([btc[0], std[0]])
    return 0


def _collect_files(run) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with _connect(settings) as conn:
            return run(conn)
    except CollectError as exc:
        counts = f" ({', '.join(f'{k}={v}' for k, v in sorted(exc.stats.items()))})" if exc.stats else ""
        print(f"수집 실패: {exc.code}{counts}. {FILE_FAILURE_HELP.get(exc.code, '')}기존 데이터는 바꾸지 않았습니다.", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})로 수집하지 못했습니다. DB 실행 상태와 마이그레이션 적용 여부를 확인해 주세요.", file=sys.stderr)
        return 1


def collect_stations(source_dir: str | None, dry_run: bool) -> int:
    from pathlib import Path

    from app.collectors import public_files, stations

    directory = Path(source_dir) if source_dir else public_files.latest_dir(stations.DATASET)
    if directory is None:
        print("보관한 원천 파일이 없습니다. 먼저 `python -m app.cli fetch stations`를 실행해 주세요.", file=sys.stderr)
        return 2
    try:
        files = {meta.source_id: (meta, content) for meta, content in public_files.load_manifest(directory)}
        btc, std = files[stations.SOURCE_ID], files[stations.STD_SOURCE_ID]
    except (CollectError, KeyError) as exc:
        print(f"원천 파일 기록을 읽지 못했습니다({getattr(exc, 'code', 'MANIFEST_INVALID')}).", file=sys.stderr)
        return 1
    print(f"원천 파일: {directory}")
    _print_files([btc[0], std[0]])

    def run(conn) -> int:
        if dry_run:
            codes = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
            extracted = stations.extract(btc, std, codes)
            print("수집 확인(저장하지 않음)")
            stats = extracted.stats
        else:
            result = stations.collect(conn, btc, std)
            extracted, stats = result.extracted, result.stats
            print(f"수집 완료(원천 기준일 {result.job['base_date']})")
        _print_stats(stats)
        for issue in extracted.issues:
            print(f"  [원천 확인] {issue}")
        return 0

    return _collect_files(run)


def collect_waste(file: str, downloaded_at: str, download_url: str, base_date: str | None, dry_run: bool, mode: str = "snapshot") -> int:
    from datetime import date as _date
    from pathlib import Path

    from app.collectors import public_files, waste

    try:
        when = datetime.fromisoformat(downloaded_at)
        if when.tzinfo is None:
            raise ValueError
        base = _date.fromisoformat(base_date) if base_date else None
        meta, content = public_files.describe_local(Path(file), waste.SOURCE_ID, download_url, when, base)
    except ValueError:
        print("--downloaded-at은 시간대를 포함한 ISO 시각(예: 2026-11-28T10:00:00+09:00), --base-date는 YYYY-MM-DD여야 합니다.", file=sys.stderr)
        return 2
    except OSError:
        print("원천 파일을 읽지 못했습니다.", file=sys.stderr)
        return 2
    except CollectError as exc:
        print(f"원천 파일 오류: {exc.code}", file=sys.stderr)
        return 1
    _print_files([meta])
    try:
        missing = public_files.missing_headers(content, waste.REQUIRED)
    except CollectError:
        missing = []
    if missing:
        print(f"  필수 헤더 없음: {', '.join(missing)}", file=sys.stderr)

    def run(conn) -> int:
        if dry_run:
            codes = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
            extracted = waste.extract(content, codes)
            print("수집 확인(저장하지 않음)")
            stats = extracted.stats
        else:
            result = waste.collect(conn, (meta, content), mode=mode)
            extracted, stats = result.extracted, result.stats
            print(f"수집 완료(기준일 {result.job['base_date']})")
        _print_stats(stats)
        print("  구·군별 관리구역: " + ", ".join(f"{d}({n})" for d, n in sorted(extracted.by_district.items())))
        print("  자료 없는 구·군: " + (", ".join(extracted.missing_districts) or "없음"))
        return 0

    return _collect_files(run)


def query(kind: str, args) -> int:
    from app.repositories import InvalidCoordinate, StationRepository, WasteRuleRepository

    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with _connect(settings) as conn:
            if kind == "stations-summary":
                for r in StationRepository(conn).summary():
                    print(f"{r['scope']:9} {r['operator']:6} {r['line']:10} 역 {r['stations']:3} · 좌표 {r['with_coord']:3} · 환승 묶음 {r['in_transfer_group']}")
            elif kind == "stations-nearest":
                scopes = ("core", "adjacent", "extended") if args.include_extended else ("core", "adjacent")
                for r in StationRepository(conn).nearest(args.lat, args.lng, limit=args.limit, scopes=scopes, group_transfers=not args.no_group):
                    print(f"{r['distance_m']:>6} m(직선거리)  {r['name']} [{'·'.join(r['lines'])}] {r['operator_name']} ({r['id']})")
            elif kind == "waste-coverage":
                for r in WasteRuleRepository(conn).coverage():
                    print(f"{r['name']:5} 관리구역 {r['zones']:3} · 규칙 {r['rules']:4} · 기준일 {r['base_date'] or '-'}")
            elif kind == "waste-rules":
                result = WasteRuleRepository(conn).for_district(args.district, args.type, args.area)
                if not result["available"]:
                    print(f"{result['district']}: 수집된 배출 규칙 없음(다른 지역 규칙으로 대신하지 않음)")
                for zone in result["zones"][: args.limit]:
                    print(f"■ {zone['managementArea']} / {zone['targetArea'] or '-'} / {zone['placeType'] or '-'} {zone['place'] or ''}")
                    for rule in zone["rules"]:
                        print(f"   {rule['wasteType']}: 요일 원문={rule['daysRaw']!r} 해석={rule['days']} 시각={rule['startTimeRaw']}~{rule['endTimeRaw']}")
                        print(f"     방법: {rule['method']}")
                    print(f"   미수거일: {zone['uncollectedDays']} · {zone['department']} {zone['departmentPhone']} · 기준일 {zone['baseDate']}")
    except (InvalidCoordinate, ValueError) as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})", file=sys.stderr)
        return 1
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


OCR_FILES = (
    ("korean_PP-OCRv5_rec_mobile.onnx", "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx",
     "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b"),
    ("ppocrv5_korean_dict.txt", "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/paddle/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile/ppocrv5_korean_dict.txt",
     "a88071c68c01707489baa79ebe0405b7beb5cca229f4fc94cc3ef992328802d7"),
)


def download_ocr_models() -> int:
    """RapidOCR 3.10 공식 배포 목록의 한국어 인식 모델(SHA-256은 rapidocr/default_models.yaml과 같음)과 문자 사전."""
    import hashlib

    import httpx
    target = Path(get_settings().ocr_model_dir)
    target.mkdir(parents=True, exist_ok=True)
    for name, url, sha in OCR_FILES:
        path = target / name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            print(f"이미 있음: {name}")
            continue
        try:
            response = httpx.get(url, follow_redirects=True, timeout=120)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            print(f"OCR 모델 내려받기 실패({type(exc).__name__})", file=sys.stderr)
            return 1
        if hashlib.sha256(response.content).hexdigest() != sha:
            print(f"OCR 모델 해시 불일치: {name}(저장하지 않음)", file=sys.stderr)
            return 1
        path.write_bytes(response.content)
        print(f"받음: {name}")
    print(f"OCR 모델 준비 완료: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="관리자 계정 생성")
    admin.add_argument("--username", required=True)
    fetch = sub.add_parser("fetch", help="공식 공개 파일 내려받기(data/raw에 보관, DB 변경 없음)")
    fetch.add_argument("dataset", choices=["stations"])
    collect = sub.add_parser("collect", help="공공데이터 수집")
    collect.add_argument("dataset", choices=["benefits", "documents", "rent", "rent-csv", "stations", "waste", "schools", "school-locations", "admin-dongs"])
    collect.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    collect.add_argument("--source-dir", help="stations: fetch로 보관한 폴더(기본: 가장 최근)")
    collect.add_argument("--file", help="waste: 공식 화면에서 내려받은 CSV 경로 / rent-csv: 실거래가 공개시스템 아파트(전월세) CSV / school-locations: 위치 CSV / admin-dongs: 행정안전부 jscode ZIP")
    collect.add_argument("--sgis", help="admin-dongs: SGIS 행정구역 경계 ZIP(없으면 대표 좌표 없이 코드·관계만)")
    collect.add_argument("--codes", help="(rent-csv) 행정안전부 jscodeYYYYMMDD.zip")
    collect.add_argument("--addresses", help="(rent-csv) 도로명주소 한글 전체분 ZIP(없으면 관할 관계만으로 연결)")
    collect.add_argument("--plan", action="store_true", help="(rent) 외부 호출 없이 예상 호출 수만 계산")
    collect.add_argument("--districts", help="(rent) 구·군 코드 쉼표 구분. 생략하면 16개 전부")
    collect.add_argument("--months", type=int, default=12, help="(rent) 최근 개월 수 1~12. 생략하면 12")
    collect.add_argument("--downloaded-at", help="waste: 내려받은 시각(ISO, 시간대 포함)")
    collect.add_argument("--download-url", default="https://file.localdata.go.kr/file/household_waste_info/info",
                         help="waste: 내려받은 공식 주소")
    collect.add_argument("--base-date", help="waste: 원천 데이터 기준일(YYYY-MM-DD, 파일명에 없을 때)")
    collect.add_argument("--mode", choices=["snapshot", "incremental"], default="snapshot",
                         help="waste: snapshot(기본)=파일을 전체 현재 상태로 대조. 저장된 규칙이 파일에 없고 D로도 설명되지 않으면 "
                              "전체 수집을 거부하고 기존 데이터를 유지(누락만으로 삭제하지 않음). 삭제는 원천이 D로 표시하고 저장 규칙의 "
                              "구·군이 같은 관리번호만. incremental=제공처의 증분 의미 확인 전까지 운영 사용 차단(실행 시 거부)")
    index = sub.add_parser("index", help="벡터 색인")
    index.add_argument("dataset", choices=["documents", "benefits"])
    index.add_argument("--force", action="store_true", help="내용이 같아도 새 컬렉션에 다시 만든다")
    index.add_argument("--confirm-switch", action="store_true",
                       help="documents: 새 색인을 만들고 서비스 검색 대상을 바꾼다(B 승인 후에만). 없으면 바꾸지 않는다")
    models = sub.add_parser("models", help="로컬 모델")
    models.add_argument("action", choices=["download", "download-ocr"])
    q = sub.add_parser("query", help="저장된 역·배출 규칙 조회")
    q.add_argument("kind", choices=["stations-summary", "stations-nearest", "waste-coverage", "waste-rules"])
    q.add_argument("--lat", type=float)
    q.add_argument("--lng", type=float)
    q.add_argument("--limit", type=int, default=3)
    q.add_argument("--include-extended", action="store_true", help="동해선·부산김해경전철 포함")
    q.add_argument("--no-group", action="store_true", help="환승역을 노선별로 따로 표시")
    q.add_argument("--district")
    q.add_argument("--type", choices=["general", "food", "recyclable", "temporary_bulk"])
    q.add_argument("--area")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # 콘솔이 표시하지 못하는 문자 때문에 실패하지 않게 한다.
    if args.command == "create-admin":
        return create_admin(args.username)
    if args.command == "fetch":
        return fetch_stations()
    if args.command == "collect":
        if args.dataset == "documents":
            return collect_documents()
        if args.dataset == "admin-dongs":
            if not args.file:
                parser.error("admin-dongs에는 --file이 필요합니다.")
            return collect_admin_dongs(args.file, args.sgis, args.dry_run)
        if args.dataset == "school-locations":
            if not args.file:
                parser.error("school-locations에는 --file이 필요합니다.")
            return collect_school_locations(args.file, args.dry_run)
        if args.dataset == "schools":
            return collect_schools(args.dry_run)
        if args.dataset == "rent-csv":
            return collect_rent_csv(args.file, args.codes, args.addresses, args.dry_run)
        if args.dataset == "rent":
            return collect_rent(args.dry_run, args.plan, _parse_districts(args.districts), args.months)
        if args.dataset == "stations":
            return collect_stations(args.source_dir, args.dry_run)
        if args.dataset == "waste":
            if not args.file or not args.downloaded_at:
                print("waste 수집에는 --file과 --downloaded-at이 필요합니다.", file=sys.stderr)
                return 2
            if args.mode == "incremental":
                # 제공처의 증분 파일 의미(누락·빈 값·D)가 확인되기 전에는 운영에 쓰지 않는다(코드·테스트 경로만 유지).
                print("incremental 모드는 제공처의 증분 파일 의미 확인 전까지 사용할 수 없습니다. 전체 파일로 snapshot 수집해 주세요.", file=sys.stderr)
                return 2
            return collect_waste(args.file, args.downloaded_at, args.download_url, args.base_date, args.dry_run, args.mode)
        return collect_benefits(args.dry_run)
    if args.command == "index":
        if args.dataset == "documents" and not args.confirm_switch:
            # 정착 상담 색인 전환은 이용 승인 확인 뒤 사람이 정한다. 먼저 scripts/rag_candidate.py check로 후보 색인을 점검한다.
            print("정착 상담 색인을 바꾸지 않았습니다. 승인 문서만으로 만든 후보는 'python scripts/rag_candidate.py check'로 점검하고, "
                  "B 승인 후 '--confirm-switch'를 붙여 실행하세요(이용 가능 문서만 색인, 기존 컬렉션은 지우지 않음).", file=sys.stderr)
            return 2
        return index_documents(args.force) if args.dataset == "documents" else index_benefits()
    if args.command == "models":
        return download_ocr_models() if args.action == "download-ocr" else download_models()
    if args.command == "query":
        if args.kind == "stations-nearest" and (args.lat is None or args.lng is None):
            print("--lat과 --lng가 필요합니다.", file=sys.stderr)
            return 2
        if args.kind == "waste-rules" and not args.district:
            print("--district가 필요합니다.", file=sys.stderr)
            return 2
        return query(args.kind, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
