"""DATA-01 대한민국 공공서비스(혜택) 정보 수집·정제·적재(FR-010·011, AI-REQ-06).

- 목록(serviceList)·상세(serviceDetail)·지원조건(supportConditions)을 모두 받아 부산광역시·부산 구·군 소관 서비스만 남긴다.
- 자격·금액·기한은 원문 문구를 그대로 저장한다. 원문에 없는 값은 만들지 않는다(빈 값으로 두고 화면에서 '원문 확인' 안내).
- 연령·가구 코드는 공식 지원조건 값에서 확인되는 것만 저장한다. 비어 있으면 제한 없음 또는 미확인이며 목록에서 제외하지 않는다.
- 세 목록이 모두 완전하고 서로 맞을 때만 반영한다(_check_complete). 일부라도 빠지거나 실패하면 아무것도 반영하지 않고
  기존 데이터·활성 상태·최근 수집일을 그대로 둔다(반영은 하나의 트랜잭션). 제공 종료 표시도 완전한 결과에만 적용된다.
"""
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import psycopg

from app.repositories import BenefitRepository, BenefitRow, CollectionJobRepository, DataSourceRepository, DistrictRepository, JobConflict
from app.schemas import AGE_GROUPS, DISTRICTS, HOUSEHOLD_TYPES

from . import CollectError
from .odcloud import OdcloudClient

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-01"
DATASET = "benefits"
LIST_PATH, DETAIL_PATH, CONDITION_PATH = "/gov24/v3/serviceList", "/gov24/v3/serviceDetail", "/gov24/v3/supportConditions"
KST = timezone(timedelta(hours=9))  # 한국은 서머타임이 없다.
_LOCK_ID = 7_201_127  # 이 수집기 전용 advisory lock

# 반영 전 안전 기준. 원천 형식 변경·잘린 응답으로 정상 데이터를 잃지 않게 한다.
MIN_KEEP_RATIO = 0.5  # 새 결과가 기존 건수의 이 비율보다 적으면 중단
MAX_INVALID_RATIO = 0.2
MAX_BLANK_RATIO = 0.5  # 행은 있어도 같은 항목이 이 비율보다 많이 비면 원천 이상으로 본다.

# 공식 명세의 필드 이름. 값은 비어 있을 수 있지만(null·빈 문자열) 이름 자체가 없으면 불완전한 응답이다.
_LIST_FIELDS = (
    "서비스ID", "서비스명", "소관기관명", "사용자구분", "서비스목적요약", "지원대상", "선정기준", "지원내용", "신청방법", "신청기한",
    "상세조회URL", "전화문의", "수정일시",
)
_DETAIL_FIELDS = (
    "서비스ID", "소관기관명", "서비스목적", "지원대상", "선정기준", "지원내용", "신청방법", "신청기한", "구비서류", "문의처",
    "온라인신청사이트URL", "수정일시",
)
_HOUSEHOLD_FIELDS = ("JA0401", "JA0402", "JA0403", "JA0404", "JA0410", "JA0411", "JA0412", "JA0413", "JA0414")
_AGE_FIELDS = ("JA0110", "JA0111")
_CONDITION_FIELDS = ("서비스ID", "JA0301", "JA0302", "JA0303", "JA0322", *_AGE_FIELDS, *_HOUSEHOLD_FIELDS)
# 항목별 허용 자료형. 공식 Swagger(string·integer)와 보관한 실제 원본 10,895건 × 3목록에서 확인한 값이 같다.
# 문자 항목은 문자열·null, 대상연령은 정수·null, 조건 표시는 'Y'(또는 'N'·빈 문자열)·null이다.
_FLAG_FIELDS = frozenset(_CONDITION_FIELDS) - {"서비스ID", *_AGE_FIELDS}
# 실제 자료에서 늘 채워져 있는 항목 묶음(묶음 안의 값이 모두 비면 빈 것으로 센다).
_LIST_FILLED = (("지원대상",), ("지원내용",), ("신청방법",), ("신청기한",), ("전화문의",), ("수정일시",), ("사용자구분",))
_DETAIL_FILLED = (("지원대상",), ("지원내용",), ("신청방법",), ("신청기한",), ("구비서류",), ("문의처",), ("수정일시",))
_CONDITION_FILLED = (_AGE_FIELDS, _HOUSEHOLD_FIELDS)

_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
_AGENCY = re.compile(r"부산광역시\s*(.*)")
_DATE = re.compile(r"(\d{4})[-./]?(\d{2})[-./]?(\d{2})")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_TEXT = 50_000
_AGE_RANGES = {"under-19": (0, 18), "19-34": (19, 34), "35-49": (35, 49), "50-64": (50, 64), "65-plus": (65, 200)}


def clean(value: object) -> str:
    """공백·줄바꿈·제어 문자만 정리한다. 문구는 바꾸지 않는다."""
    if value is None or isinstance(value, (bool, list, dict)):
        return ""
    text = unicodedata.normalize("NFC", str(value)).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in _CONTROL.sub("", text).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def classify_agency(name: object) -> tuple[str, str | None] | None:
    """소관기관명이 부산광역시면 ('city', None), 부산 구·군이면 ('district', 구·군). 그 밖에는 None(추정하지 않음)."""
    match = _AGENCY.fullmatch(re.sub(r"\s+", " ", clean(name)))
    if not match:
        return None
    rest = match.group(1)
    if not rest:
        return "city", None
    return ("district", rest) if rest in DISTRICTS else None


def is_busan_like(name: object) -> bool:
    """소관으로 확정하지 않았지만 사람이 확인해야 할 기관명(산하 기관, 시 이름이 빠진 구·군 등)."""
    text = clean(name)
    return "부산" in text or text in DISTRICTS


def http_url(value: object) -> str | None:
    """사용자 정보가 없는 절대 http(s) 주소만(프론트 safeHttpUrl과 같은 기준)."""
    text = clean(value)
    if not text or not text.isascii() or re.search(r"[\s\\]", text):
        return None
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - 잘못된 포트면 ValueError
    except ValueError:
        return None
    ok = text.startswith(("http://", "https://")) and parts.hostname and "@" not in parts.netloc
    return text if ok else None


def source_date(value: object, today: date) -> date | None:
    match = _DATE.match(clean(value))
    if not match:
        return None
    try:
        found = date(*map(int, match.groups()))
    except ValueError:
        return None
    return found if date(2000, 1, 1) <= found <= today else None


def age_groups(conditions: dict) -> list[str]:
    """대상연령(JA0110 시작~JA0111 종료)과 겹치는 연령대. 값이 없거나 범위를 벗어나거나 서로 맞지 않거나 0~0이면 미확인([])."""
    start, end = conditions.get("JA0110"), conditions.get("JA0111")
    if start is None and end is None:
        return []
    low, high = 0 if start is None else start, 200 if end is None else end
    # 한쪽 값이 이상하면(실제 원천에 120000이 있다) 그쪽만 없는 것으로 보아 범위를 넓히지 않는다.
    if not (_is_age(low) and _is_age(high)) or low > high or high == 0:
        return []
    return [code for code in AGE_GROUPS if low <= _AGE_RANGES[code][1] and _AGE_RANGES[code][0] <= high]


def _is_age(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 200


# 가구 형태를 특정하는 공식 코드. 그 밖의 가구상황(다문화·북한이탈·무주택·신규전입·해당없음)은 가구 형태를 정하지 않는다.
# 한부모/조손(JA0403)에는 조손가정이 함께 들어 있어 '기타'도 후보로 둔다.
_HOUSEHOLD_FLAGS = {"JA0404": ("single",), "JA0403": ("with-children", "other"), "JA0411": ("with-children",), "JA0414": ("with-children", "other")}
_ANY_HOUSEHOLD_FLAGS = ("JA0401", "JA0402", "JA0410", "JA0412", "JA0413")


def household_types(conditions: dict) -> list[str]:
    """가구 형태가 특정된 경우에만 코드로 바꾼다. 특정되지 않으면 제한 없음·미확인([])."""
    def flag(code: str) -> bool:
        return clean(conditions.get(code)).upper() == "Y"

    if any(flag(code) for code in _ANY_HOUSEHOLD_FLAGS):
        return []
    # 예비부모·임산부·출산(JA0301~0303)이 대상으로 특정되면(JA0322 해당없음이 아님) 아직 자녀가 없는 가구도 후보다.
    # 실제 자료에는 첫째 출생부터 주는 지원에 다자녀(JA0411)만 표시된 경우가 있다.
    if not flag("JA0322") and any(flag(code) for code in ("JA0301", "JA0302", "JA0303")):
        return []
    found = {value for code, values in _HOUSEHOLD_FLAGS.items() if flag(code) for value in values}
    return [code for code in HOUSEHOLD_TYPES if code in found]


class InvalidRow(Exception):
    pass


def _lines(text: str) -> str:
    """원천의 여러 값 구분 기호(||)를 줄바꿈으로만 바꾼다."""
    return "\n".join(part.strip() for part in text.split("||") if part.strip())


def normalize(item: dict, detail: dict, conditions: dict, district_codes: dict[str, str], today: date) -> BenefitRow:
    """원천 1건 → 적재 행. 필수 값(ID·이름·소관 기관·원문 링크)이 없거나 형식이 잘못되면 InvalidRow."""
    level_district = classify_agency(item.get("소관기관명"))
    if level_district is None:
        raise InvalidRow("agency")
    level, district = level_district

    def pick(name: str) -> str:
        """같은 항목이 상세와 목록에 모두 있으면 상세를 쓴다."""
        return clean(detail.get(name)) or clean(item.get(name))

    service_id, title = clean(item.get("서비스ID")), clean(item.get("서비스명"))
    url = http_url(item.get("상세조회URL"))
    if not _ID.fullmatch(service_id):
        raise InvalidRow("id")
    if not title or len(title) > 500:
        raise InvalidRow("title")
    if url is None:
        raise InvalidRow("url")

    support = pick("지원내용")
    content = [support] if support else []
    content += [f"[{label}]\n{pick(label)}" for label in ("선정기준", "구비서류") if pick(label)]
    apply_method = _lines(pick("신청방법"))
    # 링크가 아니라 문구로만 보여 주므로 원문 그대로 둔다(주소 안의 &amp; 표기만 되돌린다).
    online = clean(detail.get("온라인신청사이트URL")).replace("&amp;", "&")
    if online:
        apply_method = f"{apply_method}\n온라인 신청: {online}".strip()
    row = BenefitRow(
        id=service_id, title=title, agency=re.sub(r"\s+", " ", clean(item.get("소관기관명"))), level=level,
        district_code=district_codes[district] if district else None,
        target=pick("지원대상"), summary=support or clean(item.get("서비스목적요약")) or clean(detail.get("서비스목적")),
        content="\n\n".join(content), apply_method=apply_method, apply_period=_lines(pick("신청기한")) or None,
        contact=_lines(clean(detail.get("문의처")) or clean(item.get("전화문의"))) or None, url=url,
        age_groups=age_groups(conditions), household_types=household_types(conditions), user_types=clean(item.get("사용자구분")) or None,
        base_date=source_date(pick("수정일시"), today), source_id=SOURCE_ID,
    )
    if any(len(text) > _MAX_TEXT for text in (row.target, row.summary, row.content, row.apply_method, row.apply_period or "", row.contact or "")):
        raise InvalidRow("too_long")
    return row


@dataclass
class Extracted:
    rows: list[BenefitRow]
    seen_ids: set[str]  # 원천에서 확인한 부산 소관 ID(형식 오류 포함). 여기 없는 기존 행만 제공 종료로 본다.
    unlisted_ids: set[str]  # 상세·지원조건에는 있는데 목록에 없는 ID. 기존 활성 혜택이 여기 있으면 목록이 불완전한 것이다.
    stats: dict[str, int]
    invalid_reasons: Counter = field(default_factory=Counter)
    held_agencies: Counter = field(default_factory=Counter)
    agency_types: Counter = field(default_factory=Counter)
    user_types: Counter = field(default_factory=Counter)


def _valid_type(name: str, value: object) -> bool:
    if value is None:
        return True
    if name in _AGE_FIELDS:
        return isinstance(value, int) and not isinstance(value, bool)
    if not isinstance(value, str):
        return False
    return name not in _FLAG_FIELDS or value.strip().upper() in ("", "Y", "N")


def _check_types(name: str, rows: Iterable[dict], fields: tuple[str, ...]) -> None:
    """정제 전에 확인한다. 객체·배열 등을 빈 값으로 바꾸면 원천이 비운 것과 구분할 수 없으므로 한 건이라도 있으면 실패다."""
    wrong = Counter(f for row in rows for f in fields if not _valid_type(f, row.get(f)))
    if wrong:
        raise CollectError("SOURCE_BAD_TYPE", {f"{name}:{f}": n for f, n in wrong.items()})


def _by_id(rows: Iterable[dict]) -> dict[str, dict]:
    """ID별 행. 공식 ID는 고유하므로 빈 ID나 중복이 있으면 페이지가 밀리거나 되풀이된 것이다(건수는 맞아도 다른 행이 빠질 수 있다)."""
    found: dict[str, dict] = {}
    total = blank = 0
    for row in rows:
        total += 1
        if not _valid_type("서비스ID", row.get("서비스ID")):
            raise CollectError("SOURCE_BAD_TYPE", {"서비스ID": 1})
        service_id = clean(row.get("서비스ID"))
        if service_id:
            found.setdefault(service_id, row)
        else:
            blank += 1
    duplicates = total - blank - len(found)
    if blank or duplicates:
        raise CollectError("SOURCE_PARTIAL", {"fetched": total, "duplicates": duplicates, "blank_id": blank})
    return found


def _check_fields(name: str, rows: Iterable[dict], fields: tuple[str, ...], filled: tuple[tuple[str, ...], ...]) -> None:
    rows = list(rows)
    broken = sum(any(f not in row for f in fields) for row in rows)
    if broken:
        raise CollectError("SOURCE_INCOMPLETE", {f"{name}_missing_fields": broken})
    for group in filled:
        blank = sum(not any(clean(row[f]) for f in group) for row in rows)
        if blank > len(rows) * MAX_BLANK_RATIO:
            raise CollectError("SOURCE_INCOMPLETE", {f"{name}_blank_values": blank})


def _check_complete(items: dict[str, dict], details: dict[str, dict], conditions: dict[str, dict]) -> None:
    """부산 소관 행이 세 목록에 모두 있고 명세의 항목을 갖췄는지 확인한다. 하나라도 어긋나면 전체를 반영하지 않는다."""
    _check_types("detail", details.values(), ("소관기관명",))  # 아래 소관 비교에 쓰므로 부산이 아닌 행도 확인한다.
    in_detail = {i for i, row in details.items() if classify_agency(row.get("소관기관명"))}
    counts = {
        "missing_detail": len(set(items) - set(details)), "missing_conditions": len(set(items) - set(conditions)),
        # 상세에는 부산 소관으로 있는데 목록에 없는 행
        "missing_list": len(in_detail - set(items)),
        # 같은 ID의 소관이 목록과 다른 행(부산시·구·군까지 같아야 한다)
        "agency_mismatch": sum(not _same_agency(row, details[i], conditions.get(i, {})) for i, row in items.items() if i in details),
    }
    if any(counts.values()):
        raise CollectError("SOURCE_INCOMPLETE", counts)
    for name, rows, fields, filled in (
        ("list", items, _LIST_FIELDS, _LIST_FILLED), ("detail", details, _DETAIL_FIELDS, _DETAIL_FILLED),
        ("conditions", conditions, _CONDITION_FIELDS, _CONDITION_FILLED),
    ):
        found = [rows[i] for i in items]
        _check_types(name, found, fields)
        _check_fields(name, found, fields, filled)


def _same_agency(listed: dict, detail: dict, conditions: dict) -> bool:
    """실제 원본은 목록·상세의 기관명이 모두 같다. 띄어쓰기 차이만 같은 기관으로 본다."""
    agency = classify_agency(listed.get("소관기관명"))
    if classify_agency(detail.get("소관기관명")) != agency:
        return False
    # 지원조건 명세에는 기관 항목이 없다. 생기면 같은 기준으로 비교한다.
    return "소관기관명" not in conditions or classify_agency(conditions["소관기관명"]) == agency


def extract(client: OdcloudClient, district_codes: dict[str, str], today: date) -> Extracted:
    """외부 API 조회와 정제. DB를 쓰지 않는다."""
    listed = _by_id(client.rows(LIST_PATH))
    _check_types("list", listed.values(), ("소관기관명",))
    no_agency = sum(not clean(row.get("소관기관명")) for row in listed.values())
    if no_agency:  # 소관을 알 수 없는 행이 있으면 부산 소관이 빠졌는지 확인할 수 없다.
        raise CollectError("SOURCE_INCOMPLETE", {"fetched": len(listed), "list_no_agency": no_agency})
    items = {i: row for i, row in listed.items() if classify_agency(row["소관기관명"])}
    if not items:
        raise CollectError("SOURCE_EMPTY", {"fetched": len(listed)})
    held = Counter(clean(row["소관기관명"])[:60] for i, row in listed.items() if i not in items and is_busan_like(row["소관기관명"]))
    agency_types = Counter(clean(row.get("소관기관유형"))[:30] or "(없음)" for row in items.values())
    user_types = Counter(clean(row.get("사용자구분"))[:60] or "(없음)" for row in items.values())

    details = _by_id(client.rows(DETAIL_PATH))
    conditions = _by_id(client.rows(CONDITION_PATH))
    _check_complete(items, details, conditions)

    rows: list[BenefitRow] = []
    reasons: Counter = Counter()
    for service_id, item in items.items():
        try:
            rows.append(normalize(item, details[service_id], conditions[service_id], district_codes, today))
        except InvalidRow as exc:
            reasons[str(exc)] += 1
    invalid = sum(reasons.values())
    # 중복이 있으면 위에서 실패하므로 여기까지 오면 항상 0이다.
    stats = {
        "fetched": len(listed), "busan": len(items), "valid": len(rows), "invalid": invalid, "duplicates": 0, "held_agencies": sum(held.values()),
    }
    if not rows or invalid > len(items) * MAX_INVALID_RATIO:
        raise CollectError("SOURCE_BAD_RESPONSE", stats)
    unlisted = (set(details) | set(conditions)) - set(listed)
    return Extracted(rows, set(items), unlisted, stats, reasons, held, agency_types, user_types)


def load(conn: psycopg.Connection, extracted: Extracted, collected_on: date) -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다. 기존 행은 지우지 않고 갱신하거나 제공 종료로만 표시한다."""
    repo = BenefitRepository(conn)
    unlisted = repo.active_among(SOURCE_ID, sorted(extracted.unlisted_ids))
    if unlisted:
        raise CollectError("SOURCE_INCOMPLETE", {"missing_list": unlisted})
    active = repo.active_count(SOURCE_ID)
    if active >= 20 and len(extracted.rows) < active * MIN_KEEP_RATIO:
        raise CollectError("SUSPICIOUS_DROP")
    counts = Counter(repo.upsert(row) for row in extracted.rows)
    withdrawn = repo.withdraw_missing(SOURCE_ID, sorted(extracted.seen_ids))
    DataSourceRepository(conn).mark_collected(SOURCE_ID, collected_on)
    return {
        "inserted": counts["inserted"], "updated": counts["updated"], "unchanged": counts["unchanged"],
        "conflicts": counts["conflict"], "withdrawn": withdrawn,
    }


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


def collect(conn: psycopg.Connection, client: OdcloudClient, *, trigger: str = "manual", now: datetime | None = None) -> CollectResult:
    """수집 1회. conn은 autocommit·dict_row 연결이어야 한다. 실패하면 이력에 남기고 기존 데이터를 유지한 채 CollectError를 던진다."""
    if not conn.autocommit:
        raise ValueError("수집은 autocommit 연결에서 실행해야 합니다.")
    today = (now or datetime.now(KST)).astimezone(KST).date()
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        return _run(conn, client, trigger, today)
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=%s", DATASET)  # 연결이 끊기면 잠금은 서버가 푼다.


def _run(conn: psycopg.Connection, client: OdcloudClient, trigger: str, today: date) -> CollectResult:
    jobs = CollectionJobRepository(conn)
    # 잠금을 얻었는데 실행 중인 이력이 있으면 이전 프로세스가 중간에 끝난 것이다.
    jobs.fail_running(DATASET, "ABANDONED")
    try:
        with conn.transaction():
            job_id = jobs.create(DATASET, trigger)["id"]
            jobs.mark_running(job_id)
    except JobConflict:
        raise CollectError("ALREADY_RUNNING") from None

    stats: dict[str, int] = {}
    try:
        codes = {d.name: d.code for d in DistrictRepository(conn).list()}
        extracted = extract(client, codes, today)
        stats |= extracted.stats
        with conn.transaction():
            loaded = load(conn, extracted, today)
            job = jobs.mark_succeeded(job_id, len(extracted.rows) - loaded["conflicts"], today, stats | loaded)
    except BaseException as exc:
        code = _failure_code(exc)
        if isinstance(exc, CollectError):
            stats |= exc.stats
        logger.error("collect_failed dataset=%s code=%s type=%s", DATASET, code, type(exc).__name__)
        try:
            jobs.mark_failed(job_id, code, True, stats or None)
        except psycopg.Error:
            logger.error("collect_job_record_failed dataset=%s", DATASET)  # 다음 실행이 ABANDONED로 정리한다.
        if isinstance(exc, CollectError) or not isinstance(exc, Exception):
            raise
        raise CollectError(code) from None
    stats |= loaded
    logger.info("collect_succeeded dataset=%s stats=%s", DATASET, stats)
    return CollectResult(job, extracted, stats)
