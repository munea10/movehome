"""운영 보조 명령. 비밀번호는 인자·환경변수가 아니라 터미널 입력(getpass)으로만 받는다.

python -m app.cli create-admin --username <아이디>
python -m app.cli collect benefits [--dry-run]     # DATA-01 수집(반복 실행 가능). --dry-run은 DB에 쓰지 않고 건수만 보여 준다.
python -m app.cli collect rent --plan              # DATA-02 예상 호출 수만 계산(외부 호출 없음)
python -m app.cli collect rent [--dry-run] [--districts 26110,26140] [--months 1]   # DATA-02 수집(기본 16개 구·군 × 최근 12개월)
python -m app.cli collect rent-csv --file <CSV> --codes <jscodeYYYYMMDD.zip> [--addresses <YYYYMM_도로명주소 한글_전체분.zip>] [--dry-run]
    # DATA-02 대체(내부 개발·검증용): 실거래가 공개시스템 CSV + 행정동 연결. Open API 수집을 대신하지 않는다.
"""
import argparse
import getpass
import re
import sys
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from app.collectors import CollectError, benefits, rent, rent_csv
from app.collectors.odcloud import OdcloudClient
from app.collectors.rtms import RtmsClient
from app.config import get_settings
from app.middleware import configure_logging
from app.repositories import AdminAccountRepository, RentRepository
from app.schemas import DISTRICTS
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
    "AUTH_DENIED": "이 API의 활용신청 승인 여부를 공공데이터포털 마이페이지에서 확인해 주세요. ",
    "AUTH_EXPIRED": "인증키 활용기간이 끝났습니다. 공공데이터포털에서 연장 신청해 주세요. ",
    "SOURCE_QUOTA": "호출 한도를 넘었습니다. 다음 날 다시 실행해 주세요. ",
    "SOURCE_UNAVAILABLE": "제공 기관 응답 오류가 반복됐습니다. 잠시 뒤 다시 실행해 주세요. ",
    "INVALID_SCOPE": "구·군 코드나 개월 수가 범위를 벗어났습니다. ",
    "AUTH_ORIGIN_DENIED": "등록되지 않은 도메인·IP입니다. 공공데이터포털 활용신청 정보를 확인해 주세요. ",
    "SOURCE_NO_DATA_CONFLICT": "거래가 저장돼 있던 달이 No Data(03)로 응답해 반영하지 않았습니다. ",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="관리자 계정 생성")
    admin.add_argument("--username", required=True)
    collect = sub.add_parser("collect", help="공공데이터 수집")
    collect.add_argument("dataset", choices=["benefits", "rent", "rent-csv"])
    collect.add_argument("--file", help="(rent-csv) 실거래가 공개시스템 아파트(전월세) CSV")
    collect.add_argument("--codes", help="(rent-csv) 행정안전부 jscodeYYYYMMDD.zip")
    collect.add_argument("--addresses", help="(rent-csv) 도로명주소 한글 전체분 ZIP(없으면 관할 관계만으로 연결)")
    collect.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    collect.add_argument("--plan", action="store_true", help="(rent) 외부 호출 없이 예상 호출 수만 계산")
    collect.add_argument("--districts", help="(rent) 구·군 코드 쉼표 구분. 생략하면 16개 전부")
    collect.add_argument("--months", type=int, default=12, help="(rent) 최근 개월 수 1~12. 생략하면 12")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # 콘솔이 표시하지 못하는 문자 때문에 실패하지 않게 한다.
    if args.command == "create-admin":
        return create_admin(args.username)
    if args.command == "collect" and args.dataset == "rent-csv":
        return collect_rent_csv(args.file, args.codes, args.addresses, args.dry_run)
    if args.command == "collect" and args.dataset == "rent":
        return collect_rent(args.dry_run, args.plan, _parse_districts(args.districts), args.months)
    if args.command == "collect":
        return collect_benefits(args.dry_run)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
