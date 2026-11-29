"""DATA-05 NEIS 학교기본정보 수집·정제·적재(FR-015·016·017, COMP-07 SchoolInfoService·COMP-11 DataCollector).

- 부산광역시교육청(ATPT_OFCDC_SC_CODE=C10) 학교만 받는다. 서버 쪽 필터가 듣지 않아 다른 교육청 행이 섞여도 여기서 한 번 더 거른다.
- 원천에 있는 값만 저장한다. NEIS는 좌표를 주지 않으므로 lat·lng는 쓰지 않는다(카카오 좌표 일괄 변환·저장은 승인 전 금지).
- 학교 코드(SD_SCHUL_CODE)가 비어 있는 행(개교 전 '가칭' 학교 등)은 식별할 수 없어 적재하지 않고 건수만 남긴다.
- 모든 페이지가 완전하고 형식이 맞을 때만 하나의 트랜잭션으로 반영한다. 일부라도 빠지거나 실패하면 아무것도 바꾸지 않고
  기존 학교·최근 수집일을 그대로 둔다.
- 삭제·제공 종료 표시를 하지 않는다(DATA-03·04와 같은 정책). 저장된 학교가 새 응답에 하나라도 없으면 설명되지 않은 누락으로 보고
  전체를 거부한다(SOURCE_MISSING_EXISTING). 폐교·운영 종료는 공식 근거를 확인한 별도 절차로만 반영한다(미구현, 후속 관리자 기능).
"""
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import psycopg

from app.repositories import CollectionJobRepository, DataSourceRepository, DistrictRepository, JobConflict, SchoolRepository, SchoolRow
from app.school_addresses import address_key
from app.schemas import DISTRICTS

from . import CollectError
from .neis import NeisClient

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-05"
DATASET = "schools"
SERVICE = "schoolInfo"
OFFICE_CODE = "C10"  # 부산광역시교육청(공식 샘플 응답 ATPT_OFCDC_SC_NM=부산광역시교육청으로 확인)
OFFICE_NAME = "부산광역시교육청"
KST = timezone(timedelta(hours=9))
# 학교 표(schools)를 쓰는 작업 공용 advisory lock. 학교 수집과 좌표 연결(school_locations)이 같은 값을 써서 동시에 실행되지 않는다
# (독립 검증 S1: 서로 다른 잠금이면 연결 도중 수집이 주소를 바꾸고 실행 중인 연결 작업을 ABANDONED로 덮어썼다).
SCHOOLS_LOCK_ID = 7_201_405
_LOCK_ID = SCHOOLS_LOCK_ID

# 공식 샘플 응답(2026-11-28)에서 확인한 항목 이름. 값은 null일 수 있지만 이름이 없으면 불완전한 응답이다.
FIELDS = (
    "ATPT_OFCDC_SC_CODE", "ATPT_OFCDC_SC_NM", "SD_SCHUL_CODE", "SCHUL_NM", "SCHUL_KND_SC_NM", "LCTN_SC_NM", "JU_ORG_NM",
    "FOND_SC_NM", "ORG_RDNZC", "ORG_RDNMA", "ORG_RDNDA", "ORG_TELNO", "HMPG_ADRES", "COEDU_SC_NM", "HS_SC_NM", "FOND_YMD", "LOAD_DTM",
)
LEVELS = {"초등학교": "elementary", "중학교": "middle", "고등학교": "high", "특수학교": "special"}

_ID = re.compile(r"[A-Za-z0-9]{1,40}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")
_HOST = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d{1,5})?(/\S*)?$")
_MAX_TEXT = 300
# 주소 첫 단어가 부산이 아닌 시·도임이 분명한 경우(정식·줄임 이름). '부산광역시'·'부산'은 부산 표기로 본다.
# 부산 밖 시·도의 정식 이름(공백을 뺀 주소의 앞부분과 비교)과 줄임 이름. 일반 '…도' 접미는 쓰지 않는다('영도' 오판 방지).
_OTHER_FULL = (
    "서울특별시", "인천광역시", "대구광역시", "광주광역시", "대전광역시", "울산광역시", "세종특별자치시", "경기도", "강원도", "강원특별자치도",
    "충청북도", "충청남도", "전라북도", "전북특별자치도", "전라남도", "경상북도", "경상남도", "제주특별자치도", "전남광주통합특별시",
)
_OTHER_SHORT = ("서울", "인천", "대구", "광주", "대전", "울산", "세종", "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주")
# 첫 단어가 줄임 시·도 + 시·군·구로 붙어 있는 경우만(예: '서울강남구', '경남양산시'). '세종대로'·'광주로' 같은 도로명은 걸리지 않는다.
_SHORT_WITH_DISTRICT = re.compile(rf"({'|'.join(_OTHER_SHORT)})[가-힣]{{1,4}}[시군구]")
_COMPACT_FOREIGN_ROAD = re.compile(rf"{_SHORT_WITH_DISTRICT.pattern}[가-힣0-9-]+(?:로|길)\d")
# 목록에 없는 새 광역 이름도 정식 접미로 끝나는 첫 부분이 부산이 아니면 타 지역으로 본다(예: 통합특별시).
_OTHER_SUFFIX = re.compile(r"(?!부산)[가-힣]{2,10}?(특별시|광역시|특별자치시|특별자치도|통합특별시)")


def clean(value: object) -> str:
    """앞뒤·연속 공백과 제어 문자만 정리한다(원천에 끝 공백이 붙은 값이 있다). 문구는 바꾸지 않는다."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", unicodedata.normalize("NFC", value))).strip()


def optional(value: object) -> str | None:
    return clean(value) or None


def website(value: object) -> str | None:
    """사용자 정보가 없는 절대 http(s) 주소. 원천에 'www.….kr'처럼 scheme 없이 적힌 호스트는 http://를 붙인다(주소 자체는 원문)."""
    text = clean(value)
    if not text or not text.isascii() or re.search(r"[\s\\\"'<>]", text):
        return None
    if not re.match(r"^https?://", text, re.IGNORECASE):
        if not _HOST.match(text):
            return None
        text = f"http://{text}"
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - 잘못된 포트면 ValueError
    except ValueError:
        return None
    if not parts.hostname or "@" in parts.netloc or "." not in parts.hostname:
        return None
    return text


def district_of(address: str) -> str | None:
    """도로명주소의 두 번째 단어가 부산 구·군 이름이면 그 이름. 그 밖에는 None(추정하지 않음)."""
    words = address.split(" ")
    # 실제 원천에 '부산 사상구 …'처럼 시 이름을 줄여 쓴 주소가 있다(2026-11-28 확인).
    if len(words) >= 2 and words[0] in ("부산광역시", "부산") and words[1] in DISTRICTS:
        return words[1]
    key = address_key(address)
    return key[0] if key else None


def address_region(address: str | None) -> str:
    """'busan'(부산광역시·부산으로 시작) | 'other'(다른 시·도로 시작함이 분명) | 'unknown'(주소 없음·시·도 표기 없음)."""
    if not address:
        return "unknown"
    first, compact = address.split(" ")[0], re.sub(r"\s+", "", address)
    if compact.startswith("부산광역시") or first == "부산" or (compact.startswith("부산") and address_key(address)):
        return "busan"
    # 4차 독립 검증: '서울특별시중구 …'처럼 공백 없이 붙은 주소가 미확인으로 분류되던 결함.
    if compact.startswith(_OTHER_FULL) or first in _OTHER_SHORT or _SHORT_WITH_DISTRICT.fullmatch(first) or _OTHER_SUFFIX.match(first):
        return "other"
    if _COMPACT_FOREIGN_ROAD.match(compact):
        return "other"
    return "unknown"


def ymd(value: object) -> date | None:
    match = _DATE.fullmatch(clean(value))
    if not match:
        return None
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        return None


def source_date(value: object, today: date) -> date | None:
    found = ymd(value)
    return found if found and date(2000, 1, 1) <= found <= today else None


def founded_date(value: object) -> date | None:
    """설립일(FOND_YMD). 개교 예정 학교는 미래 날짜가 실제로 있다(예: 2029-03-01)."""
    found = ymd(value)
    return found if found and date(1800, 1, 1) <= found <= date(2100, 12, 31) else None


class InvalidRow(Exception):
    pass


def normalize(row: dict, district_codes: dict[str, str], today: date) -> SchoolRow:
    """원천 1건 → 적재 행. 학교명·학교종류가 없거나 형식이 맞지 않으면 InvalidRow.
    도로명주소가 없으면 주소·구·군을 비워 둔 채 저장한다(독립 검증 S4, 실제 7곳). 좌표 연결은 주소 없이는 하지 않는다."""
    school_id, name, address, kind = clean(row["SD_SCHUL_CODE"]), clean(row["SCHUL_NM"]), clean(row["ORG_RDNMA"]), clean(row["SCHUL_KND_SC_NM"])
    if not _ID.fullmatch(school_id):
        raise InvalidRow("id")
    if not name or len(name) > 100:
        raise InvalidRow("name")
    if not kind:
        raise InvalidRow("kind")
    district = district_of(address) if address else None
    result = SchoolRow(
        id=school_id, office_code=OFFICE_CODE, name=name, level=LEVELS.get(kind, "other"), kind_name=kind,
        establishment_type=optional(row["FOND_SC_NM"]), coeducation=optional(row["COEDU_SC_NM"]), address=address or None,
        address_detail=optional(row["ORG_RDNDA"]), zip_code=optional(row["ORG_RDNZC"]), phone=optional(row["ORG_TELNO"]),
        website=website(row["HMPG_ADRES"]), jurisdiction=optional(row["JU_ORG_NM"]), high_school_type=optional(row["HS_SC_NM"]),
        district_code=district_codes.get(district) if district else None, base_date=source_date(row["LOAD_DTM"], today),
        source_id=SOURCE_ID, founded_on=founded_date(row["FOND_YMD"]),
    )
    if any(len(v) > _MAX_TEXT for v in vars(result).values() if isinstance(v, str)):
        raise InvalidRow("too_long")
    return result


@dataclass(frozen=True)
class HeldRow:
    """적재하지 않은 원천 행의 근거(공식 학교 코드 없음 등). 임의 ID를 만들지 않으므로 이름·종류·설립일만 남긴다."""
    reason: str
    name: str
    kind: str
    founded_on: date | None


@dataclass
class Extracted:
    rows: list[SchoolRow]
    stats: dict[str, int]
    invalid_reasons: Counter = field(default_factory=Counter)
    levels: Counter = field(default_factory=Counter)
    kinds: Counter = field(default_factory=Counter)
    held: list[HeldRow] = field(default_factory=list)


def _check_types(rows: list[dict]) -> None:
    """정제 전에 확인한다. 공식 샘플의 값은 모두 문자열 또는 null이다. 다른 자료형이 한 건이라도 있으면 원천 형식 변경으로 본다."""
    missing = sum(any(f not in row for f in FIELDS) for row in rows)
    if missing:
        raise CollectError("SOURCE_INCOMPLETE", {"rows_missing_fields": missing})
    wrong = Counter(f for row in rows for f in FIELDS if row[f] is not None and not isinstance(row[f], str))
    if wrong:
        raise CollectError("SOURCE_BAD_TYPE", dict(wrong))


def extract(client: NeisClient, district_codes: dict[str, str], today: date) -> Extracted:
    """외부 API 조회와 정제. DB를 쓰지 않는다."""
    fetched = list(client.rows(SERVICE, {"ATPT_OFCDC_SC_CODE": OFFICE_CODE}))
    _check_types(fetched)
    busan = [r for r in fetched if clean(r["ATPT_OFCDC_SC_CODE"]) == OFFICE_CODE]
    if not busan:
        raise CollectError("SOURCE_EMPTY", {"fetched": len(fetched)})
    wrong_name = sum(clean(r["ATPT_OFCDC_SC_NM"]) != OFFICE_NAME for r in busan)
    if wrong_name:  # 코드와 교육청 이름이 엇갈리면 코드 체계가 바뀐 것일 수 있다.
        raise CollectError("SOURCE_BAD_RESPONSE", {"office_name_mismatch": wrong_name})

    # S2: 부산광역시교육청 코드인데 주소가 다른 시·도로 분명하면 원천 이상이다. 부산 학교 주소를 덮어쓰지 않도록 전체를 거부한다.
    other_region = sum(address_region(clean(r["ORG_RDNMA"])) == "other" for r in busan)
    if other_region:
        raise CollectError("SOURCE_REGION_MISMATCH", {"other_region_address": other_region})
    no_code = [r for r in busan if not clean(r["SD_SCHUL_CODE"])]
    coded = [r for r in busan if clean(r["SD_SCHUL_CODE"])]
    ids = Counter(clean(r["SD_SCHUL_CODE"]) for r in coded)
    duplicates = sum(n - 1 for n in ids.values() if n > 1)
    if duplicates:  # 공식 학교 코드는 고유하므로 중복은 페이지가 밀리거나 되풀이된 것이다(다른 학교가 빠졌을 수 있다).
        raise CollectError("SOURCE_PARTIAL", {"fetched": len(fetched), "duplicates": duplicates})

    rows: list[SchoolRow] = []
    reasons: Counter = Counter()
    for raw in coded:
        try:
            rows.append(normalize(raw, district_codes, today))
        except InvalidRow as exc:
            reasons[str(exc)] += 1
    invalid = sum(reasons.values())
    stats = {
        "fetched": len(fetched), "busan": len(busan), "other_office": len(fetched) - len(busan), "held_no_code": len(no_code),
        "valid": len(rows), "invalid": invalid, "duplicates": 0,
        "no_address": sum(r.address is None for r in rows), "no_district": sum(r.district_code is None for r in rows),
        "planned": sum(bool(r.founded_on and r.founded_on > today) for r in rows), "no_website": sum(r.website is None for r in rows),
        "no_base_date": sum(r.base_date is None for r in rows),
    }
    # 형식 오류 행은 사유별 건수로만 남기고 적재하지 않는다. 저장된 학교가 이렇게 빠지면 load가 거부한다.
    if not rows:
        raise CollectError("SOURCE_BAD_RESPONSE", stats)
    held = [HeldRow("no_school_code", clean(r["SCHUL_NM"]), clean(r["SCHUL_KND_SC_NM"]), founded_date(r["FOND_YMD"])) for r in no_code]
    return Extracted(rows, stats, reasons, Counter(r.level for r in rows), Counter(r.kind_name for r in rows), held)


def load(conn: psycopg.Connection, extracted: Extracted, collected_on: date) -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다. 행을 지우거나 제공 종료로 바꾸지 않는다. 저장된 학교가 하나라도 빠지면 전체를 거부한다."""
    repo = SchoolRepository(conn)
    seen = {row.id for row in extracted.rows}
    missing = repo.active_ids(SOURCE_ID) - seen
    if missing:
        raise CollectError("SOURCE_MISSING_EXISTING", {"missing_existing": len(missing)})
    counts = Counter(repo.upsert(row) for row in extracted.rows)
    DataSourceRepository(conn).mark_collected(SOURCE_ID, collected_on)
    return {"inserted": counts["inserted"], "updated": counts["updated"], "unchanged": counts["unchanged"], "conflicts": counts["conflict"]}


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


def collect(conn: psycopg.Connection, client: NeisClient, *, trigger: str = "manual", now: datetime | None = None) -> CollectResult:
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
            logger.warning("collect_unlock_failed dataset=%s", DATASET)


def _run(conn: psycopg.Connection, client: NeisClient, trigger: str, today: date) -> CollectResult:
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
            logger.error("collect_job_record_failed dataset=%s", DATASET)
        if isinstance(exc, CollectError) or not isinstance(exc, Exception):
            raise
        raise CollectError(code) from None
    stats |= loaded
    logger.info("collect_succeeded dataset=%s stats=%s", DATASET, stats)
    return CollectResult(job, extracted, stats)
