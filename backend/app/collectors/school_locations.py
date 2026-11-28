"""DATA-05 학교 좌표: 전국초중등학교위치표준데이터(공공데이터포털 15021148, 한국교육시설안전원) → NEIS 학교에 좌표 연결.

원천 확인(2026-11-28, B가 내려받은 실제 파일)
- CSV(UTF-8 BOM) 18열: 학교ID·학교명·학교급구분·설립일자·설립형태·본교분교구분·운영상태·소재지지번주소·소재지도로명주소·
  시도교육청코드·시도교육청명·교육지원청코드·교육지원청명·생성일자·변경일자·위도·경도·데이터기준일자.
- 학교ID(B000012153 형식)와 시도교육청코드(부산 7150000)는 NEIS 학교코드(7자리)·교육청코드(C10)와 체계가 다르다.
  두 원천에 공통 식별자가 없으므로 학교명·학교급·구·군·도로명주소(도로명+건물번호)가 모두 같을 때만 연결한다.
- 초·중·고만 있다(특수·각종·외국인 학교 등은 없음). 좌표계는 공식 설명이 없으며 값의 범위로 위경도(WGS84)로 본다.

연결 원칙
- 학교명만 같다고 연결하지 않는다. 후보가 여럿이거나 한 위치 행에 NEIS 학교가 둘 이상 대응하면 연결하지 않는다.
- 좌표가 숫자가 아니거나 부산 범위를 벗어나면 그 행을 쓰지 않는다. 좌표를 만들지 않는다.
- 운영상태가 '운영'이 아닌 행(폐교 등)은 쓰지 않는다.
- 이미 연결된 학교가 새 파일에서 연결되지 않으면(누락·주소 불일치 등) 전체를 반영하지 않는다(누락만으로 좌표를 지우지 않음).
- 반영은 한 트랜잭션. 학교정보 기준일(base_date)과 좌표 기준일(location_base_date)을 따로 둔다.
- 학교 수집과 같은 advisory lock을 쓴다. 반영 트랜잭션 안에서 학교 행을 잠그고 매칭에 쓴 주소가 지금도 같은지 다시 확인한다(S1).
- 같은 학교·같은 주소인데 좌표가 MAX_COORD_SHIFT_M보다 멀리 바뀌면 자동 반영하지 않고 검토 대상으로 남긴다(S3).
  NEIS 주소와 위치 자료 주소가 함께 새 주소로 바뀐 경우(두 공식 원천이 이전을 함께 보여 줌)는 이전으로 보고 반영한다.
"""
import csv
import hashlib
import io
import logging
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import psycopg

from app.repositories import CollectionJobRepository, DataSourceRepository, JobConflict, SchoolRepository

from . import CollectError
from .schools import DATASET, KST, SCHOOLS_LOCK_ID, SOURCE_ID as SCHOOL_SOURCE_ID

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-05-LOC"
BUSAN_OFFICE_CODE = "7150000"  # 이 파일의 부산광역시교육청 코드(행정표준코드). NEIS C10과 다르다.
OPERATING = "운영"
LEVELS = {"초등학교": "elementary", "중학교": "middle", "고등학교": "high"}
# 부산광역시 행정구역을 넉넉히 감싸는 범위(가덕도·기장 포함). 이 밖의 좌표는 잘못된 값으로 본다.
BUSAN_BOUNDS = {"lat": (34.85, 35.45), "lng": (128.70, 129.40)}
HEADERS = (
    "학교ID", "학교명", "학교급구분", "설립일자", "설립형태", "본교분교구분", "운영상태", "소재지지번주소", "소재지도로명주소",
    "시도교육청코드", "시도교육청명", "교육지원청코드", "교육지원청명", "생성일자", "변경일자", "위도", "경도", "데이터기준일자",
)
MAX_FILE = 50 * 1024 * 1024
_LOCK_ID = SCHOOLS_LOCK_ID  # 학교 수집과 같은 잠금(동시 실행 금지)
# 좌표 자동 갱신 상한(m). 근거: 한 학교 부지는 보통 수백 m 안에 들어가므로(초등 표준 부지 약 1만㎡ ≈ 100m 변, 큰 고교·병설도
# 수백 m) 같은 주소에서 이보다 큰 변화는 정밀도 보정이 아니라 다른 지점(다른 학교·이전)일 가능성이 크다. 설정 변경은 코드 상수로만.
MAX_COORD_SHIFT_M = 500
_ID = re.compile(r"[A-Za-z0-9]{1,20}")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DISTRICT = re.compile(r"^(?:부산광역시|부산)\s*(\S+?[구군])\s+")
# 도로명주소의 '도로명 건물번호'(읍·면 다음, 괄호·건물명 앞). 예: '기장읍 읍내로 69' → ('읍내로', '69')
_ROAD = re.compile(r"(?:^|\s)(\S*?(?:로|길))\s*(\d+(?:-\d+)?)호?(?=\s|$|,|\()")
# 도로명은 붙여 쓰는 것이 표준 표기다('다대로22번길'). 실제 NEIS 주소에는 '다대로 22번길'처럼 띄어 쓴 값이 있다(2026-11-28 확인).
_SPLIT_ROAD = re.compile(r"(\S+(?:로|길))\s+(\d+번?(?:가|안)?길)(?=\s)")


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()


def name_key(name: str) -> str:
    """학교명 비교용(띄어쓰기만 무시). 다른 글자는 바꾸지 않는다."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", name))


def address_key(address: str) -> tuple[str, str, str] | None:
    """도로명주소 → (구·군, 도로명, 건물번호). 형식을 읽을 수 없으면 None."""
    text = _SPLIT_ROAD.sub(r"\1\2", re.sub(r"\([^)]*\)", " ", _clean(address)))
    district = _DISTRICT.match(text)
    if not district:
        return None
    road = _ROAD.search(text[district.end():])
    if not road:
        return None
    return district.group(1), road.group(1), road.group(2)


def _date(value: object) -> date | None:
    match = _DATE.fullmatch(_clean(value))
    if not match:
        return None
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        return None


def _coord(lat: object, lng: object) -> tuple[float, float] | None:
    try:
        la, lo = float(_clean(lat)), float(_clean(lng))
    except ValueError:
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    (la_min, la_max), (lo_min, lo_max) = BUSAN_BOUNDS["lat"], BUSAN_BOUNDS["lng"]
    return (la, lo) if la_min <= la <= la_max and lo_min <= lo <= lo_max else None


@dataclass(frozen=True)
class LocationRow:
    record_id: str
    name: str
    level: str
    establishment_type: str
    address: str
    address_key: tuple[str, str, str] | None
    lat: float
    lng: float
    base_date: date


@dataclass
class ParsedFile:
    sha256: str
    rows: list[LocationRow]
    stats: dict[str, int]
    base_dates: Counter = field(default_factory=Counter)


def read_text(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if len(raw) > MAX_FILE:
        raise CollectError("SOURCE_TOO_LARGE")
    digest = hashlib.sha256(raw).hexdigest()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding), digest
        except UnicodeDecodeError:
            continue
    raise CollectError("SOURCE_FORMAT", {"bad_encoding": 1})


def parse(text: str, sha256: str) -> ParsedFile:
    """전국 파일 → 부산 운영 학교의 위치 행. DB를 쓰지 않는다."""
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration:
        raise CollectError("SOURCE_EMPTY") from None
    except csv.Error:
        raise CollectError("SOURCE_FORMAT") from None
    if tuple(header) != HEADERS:
        raise CollectError("SOURCE_FORMAT", {"missing_headers": sum(h not in header for h in HEADERS), "columns": len(header)})
    stats = Counter()
    rows: list[LocationRow] = []
    seen: Counter = Counter()
    base_dates: Counter = Counter()
    try:
        for values in reader:
            if not values or values == [""]:
                continue
            stats["total"] += 1
            if len(values) != len(HEADERS):
                raise CollectError("SOURCE_FORMAT", {"bad_width_row": stats["total"]})
            row = dict(zip(HEADERS, (_clean(v) for v in values)))
            office_busan = row["시도교육청코드"] == BUSAN_OFFICE_CODE
            address_busan = row["소재지도로명주소"].startswith(("부산광역시 ", "부산 "))
            if not office_busan and not address_busan:
                continue
            stats["busan"] += 1
            if office_busan != address_busan:
                stats["office_address_mismatch"] += 1  # 교육청과 소재지가 엇갈리면 쓰지 않는다.
                continue
            seen[row["학교ID"]] += 1
            if not _ID.fullmatch(row["학교ID"]):
                stats["bad_id"] += 1
                continue
            if row["운영상태"] != OPERATING:
                stats["not_operating"] += 1
                continue
            level = LEVELS.get(row["학교급구분"])
            if level is None:
                stats["unknown_level"] += 1
                continue
            point = _coord(row["위도"], row["경도"])
            if point is None:
                stats["bad_coordinate"] += 1
                continue
            base = _date(row["데이터기준일자"])
            if base is None:
                stats["bad_base_date"] += 1
                continue
            base_dates[base.isoformat()] += 1
            rows.append(LocationRow(
                record_id=row["학교ID"], name=row["학교명"], level=level, establishment_type=row["설립형태"],
                address=row["소재지도로명주소"], address_key=address_key(row["소재지도로명주소"]), lat=point[0], lng=point[1], base_date=base,
            ))
    except csv.Error:
        raise CollectError("SOURCE_FORMAT", {"csv_error_row": stats["total"]}) from None
    duplicates = sum(n - 1 for n in seen.values() if n > 1)
    if duplicates:
        raise CollectError("SOURCE_PARTIAL", {"duplicate_ids": duplicates})
    if not rows:
        raise CollectError("SOURCE_EMPTY", dict(stats))
    stats["usable"] = len(rows)
    return ParsedFile(sha256, rows, dict(stats), base_dates)


# ── 연결 ──
@dataclass(frozen=True)
class Link:
    school_id: str
    row: LocationRow


@dataclass
class MatchResult:
    links: list[Link]
    unlinked: dict[str, str]  # NEIS 학교 ID → 미연결 사유
    unused_rows: dict[str, str]  # 위치 행 ID → 쓰지 않은 사유
    reasons: Counter = field(default_factory=Counter)


def _school_level_kind(school: dict) -> str | None:
    return school["level"] if school["level"] in ("elementary", "middle", "high") else None


def match(schools: list[dict], rows: list[LocationRow], today: date) -> MatchResult:
    """NEIS 학교(dict: id·name·level·address·establishment_type·founded_on)와 위치 행을 연결한다."""
    by_name: dict[tuple[str, str], list[LocationRow]] = defaultdict(list)
    for row in rows:
        by_name[(name_key(row.name), row.level)].append(row)
    by_address: dict[tuple, list[LocationRow]] = defaultdict(list)
    for row in rows:
        if row.address_key:
            by_address[(row.address_key, row.level)].append(row)

    proposed: dict[str, LocationRow] = {}
    unlinked: dict[str, str] = {}
    for school in schools:
        level = _school_level_kind(school)
        if level is None:
            unlinked[school["id"]] = "level_not_in_location_data"  # 특수·각종·외국인·평생학교 등: 위치 자료 범위 밖
            continue
        if not school["address"]:
            unlinked[school["id"]] = "address_missing"  # 주소 없는 학교는 이름만으로 연결하지 않는다(S4).
            continue
        key = address_key(school["address"])
        candidates = by_name.get((name_key(school["name"]), level), [])
        if not candidates:
            founded = school.get("founded_on")
            if founded and founded > today:
                unlinked[school["id"]] = "not_opened_yet"
            elif key and by_address.get((key, level)):
                unlinked[school["id"]] = "name_mismatch_same_address"  # 교명 변경 가능성: 사람이 확인
            else:
                unlinked[school["id"]] = "not_in_location_data"
            continue
        same_address = [c for c in candidates if key and c.address_key == key]
        if len(same_address) == 1:
            found = same_address[0]
            if found.establishment_type and school.get("establishment_type") and found.establishment_type != school["establishment_type"]:
                unlinked[school["id"]] = "establishment_mismatch"
                continue
            proposed[school["id"]] = found
        elif len(same_address) > 1:
            unlinked[school["id"]] = "ambiguous_candidates"
        elif key is None:
            unlinked[school["id"]] = "address_unreadable"
        elif any(c.address_key and c.address_key[0] == key[0] for c in candidates):
            unlinked[school["id"]] = "address_mismatch"  # 같은 구·군 동명 학교인데 도로명주소가 다름(이전·주소 변경 가능성)
        else:
            unlinked[school["id"]] = "district_mismatch"  # 다른 구·군의 동명 학교만 있음

    # 위치 행 하나에 NEIS 학교가 둘 이상 대응하면 모두 미연결로 둔다.
    users = Counter(row.record_id for row in proposed.values())
    links: list[Link] = []
    for school_id, row in proposed.items():
        if users[row.record_id] > 1:
            unlinked[school_id] = "location_conflict"
        else:
            links.append(Link(school_id, row))
    linked_rows = {link.row.record_id for link in links}
    unused = {row.record_id: "no_matching_school" for row in rows if row.record_id not in linked_rows}
    return MatchResult(links, unlinked, unused, Counter(unlinked.values()))


# ── 반영 ──
@dataclass(frozen=True)
class LinkResult:
    job: dict
    parsed: ParsedFile
    matched: MatchResult
    stats: dict[str, int]


def load(conn: psycopg.Connection, parsed: ParsedFile, matched: MatchResult, addresses: dict[str, str | None]) -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다. addresses는 매칭에 쓴 학교별 주소. 하나라도 그 뒤 바뀌었으면 전체를 거부한다(SOURCE_CHANGED)."""
    from app.map_service import LatLng, straight_distance_m

    repo = SchoolRepository(conn)
    current = repo.lock_for_location(SCHOOL_SOURCE_ID)  # 행 잠금: 이 트랜잭션이 끝날 때까지 다른 쓰기가 주소를 바꾸지 못한다.
    changed = sum(1 for sid, addr in addresses.items() if sid not in current or current[sid]["address"] != addr)
    changed += len(set(current) - set(addresses))
    if changed:
        raise CollectError("SOURCE_CHANGED", {"schools_changed_during_link": changed})
    linked_before = {sid for sid, r in current.items() if r["location_record_id"] is not None}
    lost = linked_before - {link.school_id for link in matched.links}
    if lost:
        raise CollectError("SOURCE_MISSING_EXISTING", {"linked_lost": len(lost)})
    counts: Counter = Counter()
    for link in matched.links:
        old = current[link.school_id]
        matched_address = addresses[link.school_id]
        if old["lat"] is not None:
            # 4차 독립 검증: 주소 문자열이 조금만 바뀌어도(괄호 부기 등) 검사를 건너뛰던 결함. 주소 변경 여부와 관계없이
            # 검증된 좌표에서 기준보다 멀리 옮기는 것은 자동 반영하지 않는다(실제 이전도 공식 근거가 더 필요하므로 검토 보류).
            shift = straight_distance_m(LatLng(old["lat"], old["lng"]), LatLng(link.row.lat, link.row.lng))
            if shift > MAX_COORD_SHIFT_M:
                old_key = address_key(old["location_address"]) if old["location_address"] else None
                same_place = old_key is not None and old_key == address_key(matched_address)
                # 표기만 바뀐 주소(정규화 키 같음)면 검증된 좌표가 여전히 그 주소의 위치이므로 연결 근거 주소만 새 표기로 맞춘다.
                # 실질적으로 바뀐 주소면 근거 주소를 그대로 두어 이전 좌표가 새 주소의 위치로 노출되지 않게 한다(location_stale).
                repo.hold_location(link.school_id, link.row, int(round(shift)), matched_address if same_place else None)
                counts["held"] += 1
                continue
        try:
            counts[repo.set_location(link.school_id, link.row, SOURCE_ID, parsed.sha256, addresses[link.school_id])] += 1
        except LookupError:
            raise CollectError("SOURCE_CHANGED", {"schools_changed_during_link": 1}) from None
    # 출처 기준일은 실제로 저장된 좌표의 최신 기준일이다(검토 보류 후보의 기준일은 넣지 않는다). 입력 파일 기준일은 작업 이력에 따로 남긴다.
    applied = repo.location_base_date_max(SOURCE_ID)
    if applied is not None:
        DataSourceRepository(conn).mark_collected(SOURCE_ID, applied)
    return {"linked_new": counts["new"], "linked_updated": counts["updated"], "linked_unchanged": counts["unchanged"],
            "held_coordinate_jump": counts["held"]}


def link(conn: psycopg.Connection, path: Path, *, now: datetime | None = None, trigger: str = "manual") -> LinkResult:
    """위치 파일 1개로 좌표를 연결한다. conn은 autocommit·dict_row 연결이어야 한다. 실패하면 기존 좌표·기준일을 유지한다."""
    if not conn.autocommit:
        raise ValueError("autocommit 연결에서 실행해야 합니다.")
    today = (now or datetime.now(KST)).astimezone(KST).date()
    text, digest = read_text(path)
    parsed = parse(text, digest)
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        jobs = CollectionJobRepository(conn)
        # 공용 잠금을 얻었는데 실행 중인 학교 작업이 있으면 이전 프로세스가 중간에 끝난 것이다(반영은 한 트랜잭션이라 데이터는 그대로).
        jobs.fail_running(DATASET, "ABANDONED")
        try:
            with conn.transaction():
                job_id = jobs.create(DATASET, trigger)["id"]
                jobs.mark_running(job_id)
        except JobConflict:
            raise CollectError("ALREADY_RUNNING") from None
        stats = {f"location_{k}": v for k, v in parsed.stats.items()}
        try:
            schools = SchoolRepository(conn).active_for_location(SCHOOL_SOURCE_ID)
            if not schools:
                raise CollectError("SCHOOLS_NOT_COLLECTED")
            matched = match(schools, parsed.rows, today)
            addresses = {s["id"]: s["address"] for s in schools}
            stats |= {"schools": len(schools), "linked": len(matched.links), "unlinked": len(matched.unlinked),
                      "location_unused": len(matched.unused_rows)}
            stats |= {f"unlinked_{k}": v for k, v in matched.reasons.items()}
            with conn.transaction():
                loaded = load(conn, parsed, matched, addresses)
                job = jobs.mark_succeeded(job_id, len(matched.links), max(r.base_date for r in parsed.rows), stats | loaded)
        except BaseException as exc:
            code = exc.code if isinstance(exc, CollectError) else "DB_ERROR" if isinstance(exc, psycopg.Error) else "INTERNAL_ERROR"
            if isinstance(exc, CollectError):
                stats |= exc.stats
            logger.error("location_link_failed code=%s type=%s", code, type(exc).__name__)
            try:
                jobs.mark_failed(job_id, code, True, stats)
            except psycopg.Error:
                logger.error("collect_job_record_failed dataset=%s", DATASET)
            if isinstance(exc, CollectError) or not isinstance(exc, Exception):
                raise
            raise CollectError(code) from None
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=%s", DATASET)
    return LinkResult(job, parsed, matched, stats | loaded)
