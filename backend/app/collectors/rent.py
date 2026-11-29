"""DATA-02 국토교통부 아파트 전월세 실거래가 수집·정제·적재·통계(FR-007·009 입력, COMP-06·11).

수집 범위
- 부산 16개 구·군(districts 표의 법정동코드 앞 5자리 = LAWD_CD) × 최근 12개월(수집일이 속한 달의 직전 달까지 12개 달).
  신고 기한(계약 뒤 30일) 때문에 최근 달은 늦게 채워지므로 매달 12개 달을 모두 다시 받는다.
- (구·군, 연월) 하나가 수집 단위다. 모든 단위를 받고 검증한 뒤에만 한 트랜잭션으로 반영한다.
  하나라도 실패하면 아무것도 바꾸지 않는다(기존 거래·통계·수집 상태 유지, 이력에 실패 기록).
- 원천이 정상으로 '0건'을 주면 거래 없음(apt_rent_partitions.row_count = 0)으로 저장해 실패·미수집과 구분한다.

정제
- 금액 단위는 원천과 같은 만원(쉼표만 제거). 월세 0 = 전세, 1 이상 = 월세(보증부 월세·반전세 포함).
- 법정동 이름은 원문 그대로 두며 행정동으로 바꾸지 않는다. 행정동 코드는 공식 매핑 근거가 있을 때만 별도 단계에서 채운다.
- 동·호가 없는 원천이라 같은 조건의 계약이 여러 건일 수 있다. 같은 행도 모두 보존하고(seq), 같은 건수는 통계에 숫자로만 남긴다.
"""
import hashlib
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import astuple, dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import psycopg

from app.repositories import CollectionJobRepository, DataSourceRepository, DistrictRepository, JobConflict, RentRepository, RentRow

from . import CollectError
from .rtms import Partition, RtmsClient

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-02"
DATASET = "rent"
KST = timezone(timedelta(hours=9))
WINDOW_MONTHS = 12
# 이 수집기 전용 advisory lock. 통합 때 documents(7_201_128)·rag_index(7_201_129)와 겹쳐 서로 막던 번호를 바꿨다.
_LOCK_ID = 7_201_201

MAX_INVALID_RATIO = 0.05     # 전체 원천 행 중 형식 오류가 이 비율을 넘으면 원천 형식이 바뀐 것으로 본다.
MIN_KEEP_RATIO = 0.5         # 기존에 20건 이상이던 (구·군, 연월)이 이 비율 미만으로 줄면 반영하지 않는다.
MIN_KEEP_BASE = 20
MAX_DEPOSIT_MANWON = 5_000_000   # 500억 원. 넘으면 단위 오류로 본다.
MAX_MONTHLY_MANWON = 50_000      # 월 5억 원.

# 표본 기준: 건수가 MIN_SAMPLE 미만이면 중앙값을 내지 않고, OK_SAMPLE 미만이면 '표본 적음'으로 표시한다.
MIN_SAMPLE = 5
OK_SAMPLE = 20

# 원천 항목 이름(공식 기술문서와 대조, 2026-11-28). 필수 8개 외에는 빈 문자열·누락을 허용한다.
# umdCd는 기술문서 항목에 없다(오면 쓰고, 없으면 법정동 코드 NULL). 도로명 항목(roadnm 등)은 저장하지 않는다.
FIELD = {
    "district": "sggCd", "dong": "umdNm", "dong_code": "umdCd", "jibun": "jibun", "apartment": "aptNm", "apt_seq": "aptSeq",
    "year": "dealYear", "month": "dealMonth", "day": "dealDay", "deposit": "deposit", "monthly": "monthlyRent",
    "area": "excluUseAr", "floor": "floor", "build_year": "buildYear", "contract_type": "contractType",
    "contract_term": "contractTerm", "renewal_right": "useRRRight", "prev_deposit": "preDeposit", "prev_monthly": "preMonthlyRent",
}
REQUIRED = ("district", "dong", "apartment", "year", "month", "day", "deposit", "monthly")
_APT_SEQ = re.compile(r"[0-9A-Za-z_-]{1,40}")
_CONTRACT_TYPES = {"신규": "new", "갱신": "renewal"}
_RENEWAL_RIGHT = {"사용": True, "미사용": False}
_MONEY = re.compile(r"[0-9]{1,3}(,[0-9]{3})*|[0-9]+")
_INT = re.compile(r"-?[0-9]{1,4}")
_AREA = re.compile(r"[0-9]{1,4}(\.[0-9]{1,4})?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clean(value: str | None) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", unicodedata.normalize("NFC", value))).strip()


def window(today: date, months: int = WINDOW_MONTHS) -> list[date]:
    """수집일이 속한 달의 직전 달부터 거꾸로 months개 달(오래된 달부터)."""
    first = today.replace(day=1)
    found = []
    for _ in range(months):
        first = (first - timedelta(days=1)).replace(day=1)
        found.append(first)
    return found[::-1]


class InvalidRow(Exception):
    pass


def money(value: str | None, *, required: bool) -> int | None:
    """'32,000' → 32000(만원). 빈 값은 required가 아니면 None."""
    text = clean(value).replace(" ", "")
    if not text:
        if required:
            raise InvalidRow("money_missing")
        return None
    if not _MONEY.fullmatch(text):
        raise InvalidRow("money_format")
    return int(text.replace(",", ""))


def normalize(item: dict[str, str], lawd_cd: str, month: date, collected_at: datetime, stats: Counter) -> RentRow:
    """원천 1행 → 저장 행. 필수 값이 없거나 요청과 다른 지역·연월이거나 범위를 벗어나면 InvalidRow."""
    get = {key: clean(item.get(name)) for key, name in FIELD.items()}
    for key in REQUIRED:
        if FIELD[key] not in item:
            raise InvalidRow("field_missing")
        if not get[key]:
            raise InvalidRow(f"{key}_blank")
    if get["district"] != lawd_cd:
        raise InvalidRow("district_mismatch")
    try:
        contract_date = date(int(get["year"]), int(get["month"]), int(get["day"]))
    except ValueError:
        raise InvalidRow("date") from None
    if contract_date.replace(day=1) != month:
        raise InvalidRow("month_mismatch")
    deposit = money(item.get(FIELD["deposit"]), required=True)
    monthly = money(item.get(FIELD["monthly"]), required=True)
    if deposit > MAX_DEPOSIT_MANWON or monthly > MAX_MONTHLY_MANWON:
        raise InvalidRow("money_range")
    if deposit == 0 and monthly == 0:
        raise InvalidRow("money_zero")
    area = _area(get["area"])
    if get["area"] and area is None:
        stats["area_unrecognized"] += 1  # 선택 항목: 행은 저장하고 면적 구간 통계에서만 뺀다.
    apt_seq = get["apt_seq"] if _APT_SEQ.fullmatch(get["apt_seq"]) else None
    if get["apt_seq"] and apt_seq is None:
        stats["apt_seq_unrecognized"] += 1

    floor = int(get["floor"]) if _INT.fullmatch(get["floor"]) and -20 <= int(get["floor"]) <= 200 else None
    if get["floor"] and floor is None:
        stats["floor_unrecognized"] += 1
    build_year = int(get["build_year"]) if get["build_year"].isdigit() and 1900 <= int(get["build_year"]) <= 2100 else None
    contract_type = _CONTRACT_TYPES.get(get["contract_type"])
    if get["contract_type"] and contract_type is None:
        stats["contract_type_unrecognized"] += 1
    renewal = _RENEWAL_RIGHT.get(get["renewal_right"])
    if get["renewal_right"] and renewal is None:
        stats["renewal_right_unrecognized"] += 1
    try:
        prev_deposit = money(item.get(FIELD["prev_deposit"]), required=False)
        prev_monthly = money(item.get(FIELD["prev_monthly"]), required=False)
    except InvalidRow:
        prev_deposit = prev_monthly = None
        stats["prev_amount_unrecognized"] += 1
    dong_code = get["dong_code"]
    return RentRow(
        district_code=lawd_cd, contract_month=month, legal_dong_name=get["dong"],
        legal_dong_code=f"{lawd_cd}{dong_code}" if re.fullmatch(r"[0-9]{5}", dong_code) else None,
        jibun=get["jibun"] or None, apartment_name=get["apartment"], apt_seq=apt_seq, contract_date=contract_date,
        deposit_manwon=deposit, monthly_rent_manwon=monthly, area_m2=area, floor=floor, build_year=build_year,
        contract_type=contract_type, contract_term=get["contract_term"] or None, renewal_right_used=renewal,
        prev_deposit_manwon=prev_deposit, prev_monthly_rent_manwon=prev_monthly, source_id=SOURCE_ID, collected_at=collected_at,
    )


def _area(text: str) -> Decimal | None:
    """전용면적(㎡, 소수 허용 예: 59.95). 비었거나 형식·범위가 맞지 않으면 None."""
    if not _AREA.fullmatch(text):
        return None
    try:
        area = Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return area if Decimal("0") < area < Decimal("1000") else None


def _sort_key(row: RentRow) -> tuple:
    return tuple("" if v is None else str(v) for v in astuple(row)[:-1])  # 수집 시각은 비교하지 않는다.


@dataclass
class PartitionResult:
    district_code: str
    month: date
    source_total: int
    rows: list[RentRow]
    invalid: int
    digest: str
    identical: int  # 다른 행과 모든 값이 같은 행 수(동·호가 없어 구분할 수 없는 계약)
    result_code: str = "000"


def build_partition(part: Partition, month: date, collected_at: datetime, reasons: Counter, notes: Counter) -> PartitionResult:
    rows: list[RentRow] = []
    invalid = 0
    for item in part.items:
        try:
            rows.append(normalize(item, part.lawd_cd, month, collected_at, notes))
        except InvalidRow as exc:
            invalid += 1
            reasons[str(exc)] += 1
    rows.sort(key=_sort_key)
    keys = [_sort_key(r) for r in rows]
    identical = sum(n - 1 for n in Counter(keys).values() if n > 1)
    digest = hashlib.sha256(repr((part.result_code, keys)).encode()).hexdigest()
    return PartitionResult(part.lawd_cd, month, part.total, rows, invalid, digest, identical, part.result_code)


@dataclass
class Extracted:
    partitions: list[PartitionResult]
    months: list[date]
    districts: list[str]
    stats: dict[str, int]
    invalid_reasons: Counter = field(default_factory=Counter)
    notes: Counter = field(default_factory=Counter)


def extract(client: RtmsClient, districts: Iterable[str], months: list[date], collected_at: datetime) -> Extracted:
    """외부 API 조회와 정제. DB를 쓰지 않는다. 하나라도 실패하면 CollectError(지금까지 받은 것도 버린다)."""
    districts = sorted(districts)
    reasons: Counter = Counter()
    notes: Counter = Counter()
    results: list[PartitionResult] = []
    pages = 0
    for code in districts:
        for month in months:
            try:
                part = client.partition(code, month.strftime("%Y%m"))
            except CollectError as exc:
                exc.stats = exc.stats | {"failed_district": int(code), "failed_month": int(month.strftime("%Y%m")),
                                         "partitions_done": len(results), "api_calls": client.calls}
                raise
            pages += part.pages
            results.append(build_partition(part, month, collected_at, reasons, notes))
    fetched = sum(p.source_total for p in results)
    invalid = sum(p.invalid for p in results)
    stats = {
        "partitions": len(results), "empty_partitions": sum(p.source_total == 0 and p.result_code == "000" for p in results),
        "no_data_code_partitions": sum(p.result_code == "03" for p in results), "pages": pages,
        "api_calls": client.calls, "fetched": fetched, "valid": fetched - invalid, "invalid": invalid,
        "identical_rows": sum(p.identical for p in results),
    }
    if fetched and invalid > fetched * MAX_INVALID_RATIO:
        raise CollectError("SOURCE_BAD_RESPONSE", stats)
    return Extracted(results, months, districts, stats, reasons, notes)


def load(conn: psycopg.Connection, extracted: Extracted, job_id, now: datetime) -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다. 받은 (구·군, 연월)만 통째로 바꾸고 다른 단위는 건드리지 않는다."""
    repo = RentRepository(conn)
    previous = repo.partitions([(p.district_code, p.month) for p in extracted.partitions])
    dropped = [
        p for p in extracted.partitions
        if (old := previous.get((p.district_code, p.month))) and old["row_count"] >= MIN_KEEP_BASE
        and len(p.rows) < old["row_count"] * MIN_KEEP_RATIO
    ]
    if dropped:
        raise CollectError("SUSPICIOUS_DROP", {"dropped_partitions": len(dropped)})
    # 03(No Data) 코드는 정상 0건과 같은 것으로 확정하지 않았다. 거래가 저장돼 있던 단위가 03을 받으면 지우지 않고 중단한다.
    conflicts = [p for p in extracted.partitions
                 if p.result_code == "03" and (old := previous.get((p.district_code, p.month))) and old["row_count"] > 0]
    if conflicts:
        raise CollectError("SOURCE_NO_DATA_CONFLICT", {"no_data_conflicts": len(conflicts)})
    counts = Counter()
    for p in extracted.partitions:
        old = previous.get((p.district_code, p.month))
        if old and old["content_sha256"] == p.digest:
            counts["unchanged_partitions"] += 1
            repo.touch_partition(p.district_code, p.month, now, job_id)
            continue
        counts["replaced_partitions" if old else "new_partitions"] += 1
        counts["deleted_rows"] += repo.replace_partition(p.district_code, p.month, p.rows)
        counts["inserted_rows"] += len(p.rows)
        repo.save_partition(p.district_code, p.month, p.result_code, len(p.rows), p.invalid, p.source_total, p.digest, now, job_id)
    DataSourceRepository(conn).mark_collected(SOURCE_ID, now.astimezone(KST).date())
    return dict(counts)


# ── 통계 ─────────────────────────────────────────────

def sample_level(n: int) -> str:
    return "insufficient" if n < MIN_SAMPLE else "low" if n < OK_SAMPLE else "ok"


def compute_stats(conn: psycopg.Connection, months: list[date], all_districts: list[str], now: datetime, job_id=None) -> dict[str, int]:
    """최근 창의 통계를 다시 만든다(한 트랜잭션 안에서 호출). 창 안에 수집되지 않은 (구·군, 연월)이 있으면 그 수를 기록한다."""
    repo = RentRepository(conn)
    start, end = months[0], months[-1]
    groups = repo.aggregate(start, end)
    rows = []
    for g in groups:
        level = sample_level(g["n"])
        hide = level == "insufficient"
        monthly = g["housing_type"] == "monthly"

        def q(values, i, show=True):
            return None if hide or not show or values is None else round(Decimal(str(values[i])), 1)

        def avg(value, show=True):
            return None if hide or not show or value is None else Decimal(value).quantize(Decimal("0.1"), ROUND_HALF_UP)

        rows.append({
            "scope": g["scope"], "district_code": g["district_code"], "legal_dong_name": g["legal_dong_name"],
            "housing_type": g["housing_type"], "contract_scope": g["contract_scope"], "area_band": g["area_band"],
            "sample_count": g["n"], "sample_level": level,
            "deposit_avg": avg(g["dep_avg"]), "monthly_avg": avg(g["mon_avg"], monthly),
            "deposit_p25": q(g["dep"], 0), "deposit_median": q(g["dep"], 1), "deposit_p75": q(g["dep"], 2),
            "monthly_p25": q(g["mon"], 0, monthly), "monthly_median": q(g["mon"], 1, monthly), "monthly_p75": q(g["mon"], 2, monthly),
            "area_median_m2": None if hide or g["area"] is None else round(Decimal(str(g["area"])), 2),
            "window_start": start, "window_end": end, "latest_contract": g["latest"], "computed_at": now,
        })
    repo.replace_stats(rows)
    missing = repo.missing_partitions(all_districts, months)
    summary = repo.window_summary(start, end)
    repo.save_stats_run(start, end, summary["latest"], summary["n"], missing, now, job_id)
    return {"stat_rows": len(rows), "window_transactions": summary["n"], "missing_partitions": missing}


# ── 실행 ─────────────────────────────────────────────

@dataclass(frozen=True)
class CollectResult:
    job: dict
    extracted: Extracted
    stats: dict[str, int]


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, CollectError):
        return exc.code
    if isinstance(exc, psycopg.Error):
        return "DB_ERROR"
    return "INTERNAL_ERROR" if isinstance(exc, Exception) else "INTERRUPTED"


def collect(
    conn: psycopg.Connection, client: RtmsClient, *, trigger: str = "manual", now: datetime | None = None,
    districts: list[str] | None = None, months: int = WINDOW_MONTHS,
) -> CollectResult:
    """수집 1회. conn은 autocommit·dict_row 연결. districts·months로 범위를 줄일 수 있다(검증용). 실패하면 기존 데이터를 유지한다."""
    if not conn.autocommit:
        raise ValueError("수집은 autocommit 연결에서 실행해야 합니다.")
    now = (now or datetime.now(KST)).astimezone(KST)
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        return _run(conn, client, trigger, now, districts, months)
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=%s", DATASET)


def _run(conn, client, trigger, now, districts, months) -> CollectResult:
    jobs = CollectionJobRepository(conn)
    jobs.fail_running(DATASET, "ABANDONED")
    try:
        with conn.transaction():
            job_id = jobs.create(DATASET, trigger)["id"]
            jobs.mark_running(job_id)
    except JobConflict:
        raise CollectError("ALREADY_RUNNING") from None

    stats: dict[str, int] = {}
    try:
        all_districts = [d.code for d in DistrictRepository(conn).list()]
        targets = all_districts if districts is None else sorted(districts)
        if not targets or set(targets) - set(all_districts):
            raise CollectError("INVALID_SCOPE")
        if not 1 <= months <= WINDOW_MONTHS:
            raise CollectError("INVALID_SCOPE")
        month_list = window(now.date(), months)
        extracted = extract(client, targets, month_list, now)
        stats |= extracted.stats
        with conn.transaction():
            loaded = load(conn, extracted, job_id, now)
            # 통계는 항상 전체 12개월 창으로 만든다(범위를 줄인 실행이면 빠진 단위 수가 기록된다).
            computed = compute_stats(conn, window(now.date()), all_districts, now, job_id)
            job = jobs.mark_succeeded(job_id, extracted.stats["valid"], now.date(), stats | loaded | computed)
    except BaseException as exc:
        code = _failure_code(exc)
        if isinstance(exc, CollectError):
            stats |= exc.stats
        stats.setdefault("api_calls", client.calls)
        logger.error("collect_failed dataset=%s code=%s type=%s", DATASET, code, type(exc).__name__)
        try:
            jobs.mark_failed(job_id, code, True, stats or None)
        except psycopg.Error:
            logger.error("collect_job_record_failed dataset=%s", DATASET)
        if isinstance(exc, CollectError) or not isinstance(exc, Exception):
            raise
        raise CollectError(code) from None
    stats |= loaded | computed
    logger.info("collect_succeeded dataset=%s stats=%s", DATASET, stats)
    return CollectResult(job, extracted, stats)


def plan(districts: int, months: int, previous_rows: dict[tuple[str, date], int] | None = None, rows_per_page: int = 1000) -> dict[str, int]:
    """호출 수 추정(실제 호출 없음). 이전 건수를 알면 페이지 수까지, 모르면 단위당 최소 1회로 센다."""
    partitions = districts * months
    if previous_rows:
        extra = sum(max(0, -(-n // rows_per_page) - 1) for n in previous_rows.values())
    else:
        extra = 0
    return {"partitions": partitions, "min_calls": partitions, "estimated_calls": partitions + extra,
            "max_calls_with_retries": (partitions + extra) * 3}
