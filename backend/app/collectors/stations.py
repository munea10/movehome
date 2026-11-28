"""DATA-03 부산 도시철도 역정보 수집·정제·적재(FR-008·009, COMP-06·11).

원천
- 기본: 부산교통공사_도시철도 역명정보(공공데이터포털 3077187, CSV) — 호선·역번호·역명·영문·주소·전화번호. 좌표 없음.
- 보충: 전국도시철도역사정보표준데이터(공공데이터포털 15013205, 제공 레일포털, XLSX) — 위도·경도·환승·운영기관.

범위(scope)
- core: 부산교통공사 1~4호선 중 부산 소재 역(DATA-03 원본 요구사항).
- adjacent: 부산교통공사가 운영하지만 부산 밖에 있는 역(2호선 호포~양산, 경상남도 양산시). 구·군 코드는 NULL.
- extended: 표준데이터의 동해선(한국철도공사)·부산김해경전철 역 중 주소가 부산광역시인 역. 부산 밖 역(김해시·울산)은 저장하지 않는다.

좌표 연결(검증 가능한 근거만, 추정 금지)
1. 같은 노선 + 같은 역번호 + 같은 역명(괄호 부기·'역' 접미사·공백만 무시) + 주소의 구·군 일치 → line_number_name
2. 1이 안 되면 같은 노선 + 같은 역명이 하나뿐 + 도로명주소 일치 → line_name_address(원천 역번호 오류 대비)
3. 둘 다 아니면 좌표 NULL, coord_status='unverified'. 역명만 같다고 연결하지 않는다.

환승역: 노선마다 1행(서면 1호선·서면 2호선은 각각의 좌표). 역명이 같고 표준데이터 환승 정보가 서로의 노선을 가리킬 때만 같은
transfer_group으로 묶는다(동래(1호선)와 동해선 동래역처럼 이름만 같은 다른 역은 묶지 않는다).

반영: 한 트랜잭션에서 역을 추가·갱신하고 출처 기준일·수집일·원천 파일 기록을 남긴다. 삭제는 하지 않는다 — 저장된 역이 새 파일에
없거나 좌표 확인 상태가 나빠지면 SOURCE_MISSING_EXISTING으로 전체를 거부한다(역 폐쇄는 공식 근거를 확인한 별도 절차, 미구현).
검증 실패·DB 오류면 아무것도 바꾸지 않는다.
"""
import logging
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import psycopg

from app.schemas import DISTRICTS
from app.repositories import (
    CollectionJobRepository, DataSourceRepository, JobConflict, PublicFileRepository, StationIdConflict, StationRepository, StationRow,
    StationsNotExplained,
    straight_distance_m,
)

from . import CollectError
from .public_files import SourceFile, read_csv
from .xlsx import read_first_sheet

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-03"
STD_SOURCE_ID = "DATA-03-STD"
DATASET = "stations"
KST = timezone(timedelta(hours=9))
_LOCK_ID = 7_201_303

BTC_PORTAL = ("3077187", "uddi:eec55f36-0b98-43e4-bd05-b9a2dbc1d0ad")
STD_URL = "https://data.kric.go.kr/rips/dataset/download.file?type=filedata&id=32&operation=1"
STD_REFERER = "https://data.kric.go.kr/rips/M_01_01/detail.do?id=32"

BTC_HEADERS = ("호선", "역번호", "역명", "영문", "주소", "전화번호")
STD_HEADERS = ("역번호", "역사명", "노선번호", "노선명", "영문역사명", "환승역구분", "환승노선번호", "환승노선명", "역위도", "역경도",
               "운영기관명", "역사도로명주소", "역사전화번호", "데이터기준일자")

# 부산교통공사 호선 → 표준데이터 노선번호·노선명(표준데이터에서 확인한 값). 모르는 호선은 보류한다.
BTC_LINES = {
    "1호선": ("S2601", "부산 도시철도 1호선"), "2호선": ("S2602", "부산 도시철도 2호선"),
    "3호선": ("S2603", "부산 도시철도 3호선"), "4호선": ("L2604", "부산 경량도시철도 4호선"),
}
BTC_OPERATOR = "부산광역시 부산교통공사"
# 표준데이터의 부산 인접 노선(운영기관명, 노선번호) → (운영자 코드, 저장 노선명)
EXTENDED_LINES = {("한국철도공사", "I26K6"): ("KORAIL", "동해선"), ("부산-김해경전철㈜", "L48B1"): ("BGL", "부산김해경전철")}

# 부산·인접 지역(양산·김해·울산 남부 포함) 좌표 범위. 표준데이터 좌표가 이 밖이면 오류로 본다.
BUSAN_BOUNDS = (34.85, 35.65, 128.70, 129.45)
MIN_LINK_RATIO = 0.9  # 부산교통공사 역 중 좌표를 연결한 비율이 이보다 낮으면 반영하지 않는다.
TRANSFER_MAX_M = 600  # 같은 환승역 묶음의 노선별 좌표 간 최대 거리(넘으면 묶지 않고 기록)

_PAREN = re.compile(r"\([^)]*\)")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean(value: object) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    return re.sub(r"\s+", " ", _CONTROL.sub("", text)).strip()


def name_key(name: str) -> str:
    """역명 비교용: 괄호 부기, 공백, 끝의 '역'만 무시한다(그 밖의 글자는 그대로)."""
    key = re.sub(r"\s+", "", _PAREN.sub("", clean(name)))
    return key[:-1] if len(key) > 1 and key.endswith("역") else key


def address_key(address: str) -> str:
    text = clean(address).replace("부산시", "부산광역시")
    return re.sub(r"\s+", "", _PAREN.sub("", text))


def district_of(address: str) -> str | None:
    """'부산광역시|부산시' 다음에 오는 부산 16개 구·군 이름(긴 이름 우선, 띄어쓰기 누락 허용). 없으면 None."""
    match = re.match(r"^부산(?:광역)?시\s*(.*)$", clean(address))
    if not match:
        return None
    rest = match.group(1)
    for name in sorted(DISTRICTS, key=len, reverse=True):
        if rest.startswith(name):
            return name
    return None


def is_busan(address: str) -> bool:
    return bool(re.match(r"^부산(?:광역)?시(?:\s|$)", clean(address)))


def _coord(value: str) -> float | None:
    try:
        number = float(clean(value))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _in_busan_bounds(lat: float, lng: float) -> bool:
    lat_min, lat_max, lng_min, lng_max = BUSAN_BOUNDS
    return lat_min <= lat <= lat_max and lng_min <= lng <= lng_max


def _std_date(value: str) -> date | None:
    """표준데이터 데이터기준일자: ISO 날짜 또는 엑셀 일련번호(1900 날짜 체계)."""
    text = clean(value)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    if re.fullmatch(r"\d{5}(\.0+)?", text):
        serial = int(float(text))
        if 36526 <= serial <= 73051:  # 2000-01-01 ~ 2099-12-31
            return date(1899, 12, 30) + timedelta(days=serial)
    return None


@dataclass(frozen=True)
class StdStation:
    row_no: int
    station_no: str
    name: str
    line_code: str
    line_name: str
    name_en: str
    is_transfer: bool
    transfer_codes: tuple[str, ...]
    transfer_names: tuple[str, ...]
    lat: float
    lng: float
    operator_name: str
    address: str
    phone: str
    base_date: date | None


@dataclass
class Extracted:
    rows: list[StationRow]
    stats: dict[str, int]
    issues: list[str] = field(default_factory=list)  # 원천 오류·보류 사유(역명·번호 수준, 개인정보 없음)
    reasons: Counter = field(default_factory=Counter)
    encoding: str | None = None  # 기본 CSV의 실제 인코딩


def parse_std(content: bytes) -> tuple[list[StdStation], Counter]:
    """표준데이터 XLSX에서 부산교통공사·동해선·부산김해경전철 행만 읽는다."""
    table = read_first_sheet(content)
    if not table:
        raise CollectError("SOURCE_EMPTY")
    header = [clean(h) for h in table[0]]
    if any(name not in header for name in STD_HEADERS):
        raise CollectError("SOURCE_FORMAT", {"missing_headers": sum(name not in header for name in STD_HEADERS)})
    ix = {name: header.index(name) for name in STD_HEADERS}
    counts: Counter = Counter(total=len(table) - 1)
    result: list[StdStation] = []
    for row_no, raw in enumerate(table[1:], start=2):
        cell = lambda name: clean(raw[ix[name]]) if ix[name] < len(raw) else ""  # noqa: E731
        operator, line_code = cell("운영기관명"), cell("노선번호")
        if operator != BTC_OPERATOR and (operator, line_code) not in EXTENDED_LINES:
            continue
        counts["relevant"] += 1
        lat, lng = _coord(cell("역위도")), _coord(cell("역경도"))
        if lat is None or lng is None or not _in_busan_bounds(lat, lng) or not cell("역사명") or not cell("역번호"):
            counts["invalid"] += 1
            continue
        codes = tuple(c for c in cell("환승노선번호").split("+") if c)
        names = tuple(clean(n) for n in cell("환승노선명").split("+") if clean(n))
        result.append(StdStation(
            row_no, cell("역번호"), cell("역사명"), line_code, cell("노선명"), cell("영문역사명"), cell("환승역구분").endswith("환승역"),
            codes, names, lat, lng, operator, cell("역사도로명주소"), cell("역사전화번호"), _std_date(cell("데이터기준일자")),
        ))
    return result, counts


def _number(text: str) -> str:
    return text.lstrip("0") or "0"


def _link(line: str, number: str, name: str, address: str, std: list[StdStation]) -> tuple[StdStation | None, str | None, str | None]:
    """(표준데이터 역, 연결 방법, 문제 설명). 근거가 부족하면 (None, None, 사유)."""
    line_code = BTC_LINES[line][0]
    same_line = [s for s in std if s.operator_name == BTC_OPERATOR and s.line_code == line_code]
    by_number = [s for s in same_line if _number(s.station_no) == _number(number)]
    if len(by_number) == 1 and name_key(by_number[0].name) == name_key(name):
        found = by_number[0]
        a, b = district_of(address), district_of(found.address)
        if a and b and a != b:
            return None, None, f"{line} {number} {name}: 역번호·역명은 같지만 주소의 구·군이 다름({a}/{b})"
        return found, "line_number_name", None
    by_name = [s for s in same_line if name_key(s.name) == name_key(name)]
    if len(by_name) == 1 and address_key(by_name[0].address) == address_key(address):
        found = by_name[0]
        note = f"{line} {name}: 원천 역번호 {number}와 표준데이터 역번호 {found.station_no}가 다름(역명·도로명주소 일치로 좌표 연결)"
        return found, "line_name_address", note
    return None, None, f"{line} {number} {name}: 표준데이터에서 검증 가능한 같은 역을 찾지 못함(좌표 미확인)"


def extract(btc: tuple[SourceFile, bytes], std: tuple[SourceFile, bytes], district_codes: dict[str, str]) -> Extracted:
    btc_meta, btc_content = btc
    std_meta, std_content = std
    header, rows, encoding = read_csv(btc_content, BTC_HEADERS)
    ix = {name: header.index(name) for name in BTC_HEADERS}
    std_rows, std_counts = parse_std(std_content)
    stats: Counter = Counter(btc_total=len(rows), std_total=std_counts["total"], std_relevant=std_counts["relevant"],
                             std_invalid=std_counts["invalid"])
    reasons: Counter = Counter()
    issues: list[str] = []
    out: list[StationRow] = []

    # 1) 부산교통공사(core)
    parsed = []
    for raw in rows:
        if len(raw) != len(header):
            reasons["column_count"] += 1
            continue
        cell = {name: clean(raw[ix[name]]) for name in BTC_HEADERS}
        line, number, name, address = cell["호선"], cell["역번호"], cell["역명"], cell["주소"]
        if not line or not number or not name or not address:
            reasons["required_blank"] += 1
            continue
        if not number.isdigit():
            reasons["bad_station_no"] += 1
            continue
        if line not in BTC_LINES:
            reasons["unknown_line"] += 1
            issues.append(f"{line} {number} {name}: 알 수 없는 호선(보류)")
            continue
        if not is_busan(address) and not address.startswith("경상남도"):
            reasons["outside_region"] += 1
            issues.append(f"{line} {number} {name}: 부산·경상남도 밖 주소(보류)")
            continue
        parsed.append(cell)
    exact = Counter(tuple(c.values()) for c in parsed)
    stats["btc_exact_duplicates"] = sum(n - 1 for n in exact.values())
    unique_cells, seen = [], set()
    for c in parsed:
        key = tuple(c.values())
        if key not in seen:
            seen.add(key)
            unique_cells.append(c)
    number_count = Counter((c["호선"], c["역번호"]) for c in unique_cells)
    name_count = Counter((c["호선"], name_key(c["역명"])) for c in unique_cells)
    for c in unique_cells:
        line, number, name, address = c["호선"], c["역번호"], c["역명"], c["주소"]
        if name_count[(line, name_key(name))] > 1:
            reasons["duplicate_name_in_line"] += 1
            issues.append(f"{line} {name}: 같은 호선에 같은 역명이 여러 행(보류)")
            continue
        found, method, note = _link(line, number, name, address, std_rows)
        duplicate_no = number_count[(line, number)] > 1
        issue = note if found is not None else None
        if duplicate_no:
            stats["btc_duplicate_station_no"] += 1
            issue = f"원천 역번호 {number}가 같은 호선의 다른 역과 중복" + (f". {note}" if issue else "")
        if issue:
            issues.append(issue)
        if found is None:
            issues.append(note or f"{line} {number} {name}: 좌표 미확인")
        # 원천 역번호가 중복되면 표준데이터와 검증된 역번호로 ID를 만든다(원천 값은 station_no에 그대로 둔다).
        id_no = _number(found.station_no) if (duplicate_no and found is not None) else number
        line_code = BTC_LINES[line][0]
        district = district_of(address)
        scope = "core" if is_busan(address) else "adjacent"  # 2호선 양산 구간(부산교통공사 운영, 경상남도 양산시)
        stats[f"btc_scope_{scope}"] += 1
        if scope == "core" and district is None:
            issues.append(f"{line} {number} {name}: 주소에서 구·군을 확인하지 못함")
        out.append(StationRow(
            id=f"BTC-{line_code}-{id_no}", name=name, line=line, operator="BTC", operator_name="부산교통공사", line_code=line_code,
            scope=scope, station_no=number, std_station_no=found.station_no if found else None, name_en=c["영문"] or None,
            address=address, phone=c["전화번호"] or None, district_code=district_codes.get(district or ""),
            lat=found.lat if found else None, lng=found.lng if found else None,
            coord_status="verified" if found else "unverified", coord_match=method,
            coord_source_id=STD_SOURCE_ID if found else None, coord_base_date=found.base_date if found else None,
            base_date=btc_meta.source_base_date, source_id=SOURCE_ID, source_issue=issue,
            transfer_lines=list(found.transfer_names) if found and found.is_transfer else [], transfer_group=None,
        ))
        stats["btc_verified" if found else "btc_unverified"] += 1
        stats[f"btc_match_{method}" if method else "btc_match_none"] += 1

    # 2) 동해선·부산김해경전철(extended, 부산 주소만)
    for s in std_rows:
        if s.operator_name == BTC_OPERATOR:
            continue
        operator, line_name = EXTENDED_LINES[(s.operator_name, s.line_code)]
        if not is_busan(s.address):
            stats[f"std_outside_busan_{operator}"] += 1
            continue
        district = district_of(s.address)
        out.append(StationRow(
            id=f"{operator}-{s.line_code}-{s.station_no}", name=s.name, line=line_name, operator=operator,
            operator_name="한국철도공사" if operator == "KORAIL" else "부산-김해경전철㈜", line_code=s.line_code, scope="extended",
            station_no=s.station_no, std_station_no=s.station_no, name_en=s.name_en or None, address=s.address, phone=s.phone or None,
            district_code=district_codes.get(district or ""), lat=s.lat, lng=s.lng, coord_status="verified", coord_match="same_source",
            coord_source_id=STD_SOURCE_ID, coord_base_date=s.base_date, base_date=std_meta.source_base_date, source_id=STD_SOURCE_ID,
            source_issue=None, transfer_lines=list(s.transfer_names) if s.is_transfer else [], transfer_group=None,
        ))
        stats[f"extended_{operator}"] += 1

    ids = Counter(r.id for r in out)
    keys = Counter((r.line, r.name) for r in out)
    dup = {i for i, n in ids.items() if n > 1} | {r.id for r in out if keys[(r.line, r.name)] > 1}
    if dup:
        reasons["id_conflict"] += len(dup)
        issues.extend(f"{i}: 저장 ID 또는 (노선, 역명) 충돌(보류)" for i in sorted(dup))
        out = [r for r in out if r.id not in dup]
    out = _group_transfers(out, issues)

    invalid = sum(reasons.values())
    stats |= {f"held_{k}": v for k, v in reasons.items()}
    stats["held"] = invalid
    stats["valid"] = len(out)
    stats["missing_district"] = sum(r.district_code is None for r in out)
    # 허용 오차 없음: 한 행이라도 구조 손상(열 수)·필수 항목 오류·보류가 있으면 파일 전체를 반영하지 않는다.
    # 반영은 "없는 역 삭제"를 포함하므로, 불완전한 파일로 정상 역이 지워지지 않게 한다.
    # 선택 항목(영문·전화번호)의 빈 값은 열이 있으면 오류가 아니다.
    if stats["btc_total"] == 0:
        raise CollectError("SOURCE_EMPTY", dict(stats))
    if reasons["column_count"]:
        raise CollectError("SOURCE_PARTIAL", dict(stats))
    if invalid:
        raise CollectError("SOURCE_INVALID", dict(stats))
    if stats["std_relevant"] == 0 or stats["std_invalid"]:
        raise CollectError("STD_SOURCE_INVALID", dict(stats))
    core = stats["btc_verified"] + stats["btc_unverified"]
    if core and stats["btc_verified"] < core * MIN_LINK_RATIO:
        raise CollectError("COORD_LINK_LOW", dict(stats))  # 표준데이터 형식·버전이 달라진 것으로 보고 반영하지 않는다.
    extracted = Extracted(out, dict(stats), issues, reasons)
    extracted.encoding = encoding
    return extracted


def _line_aliases(row: StationRow) -> set[str]:
    aliases = {row.line, row.line_code}
    if row.operator == "BTC":
        aliases.add(BTC_LINES[row.line][1])
    return aliases


def _group_transfers(rows: list[StationRow], issues: list[str]) -> list[StationRow]:
    """같은 역명 + 한쪽 이상의 표준데이터 환승 정보가 다른 쪽 노선을 가리킬 때만 묶는다."""
    by_name: dict[str, list[StationRow]] = defaultdict(list)
    for r in rows:
        by_name[name_key(r.name)].append(r)
    parent = {r.id: r.id for r in rows}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for group in by_name.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a.line == b.line:
                    continue
                linked = bool(set(a.transfer_lines) & _line_aliases(b)) or bool(set(b.transfer_lines) & _line_aliases(a))
                if not linked:
                    continue
                if a.lat is not None and b.lat is not None and straight_distance_m(a.lat, a.lng, b.lat, b.lng) > TRANSFER_MAX_M:
                    issues.append(f"{a.id}·{b.id}: 환승 정보는 있으나 좌표가 {TRANSFER_MAX_M}m보다 멀어 묶지 않음")
                    continue
                parent[find(a.id)] = find(b.id)
    members: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        members[find(r.id)].append(r.id)
    group_of = {i: f"TG-{min(ids)}" for ids in members.values() if len(ids) > 1 for i in ids}
    return [StationRow(**{**vars(r), "transfer_group": group_of.get(r.id)}) for r in rows]


# ── 반영 ─────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CollectResult:
    job: dict
    extracted: Extracted
    stats: dict[str, int]


def load(conn: psycopg.Connection, extracted: Extracted, files: list[SourceFile], job_id, collected_on: date) -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다."""
    repo = StationRepository(conn)
    try:
        counts = repo.replace_all((SOURCE_ID, STD_SOURCE_ID), extracted.rows)
    except StationIdConflict:
        raise CollectError("ID_CONFLICT") from None
    except StationsNotExplained as exc:  # 저장된 역이 파일에 없음·좌표 확인 상태 후퇴 → 전체 거부(삭제 정책)
        raise CollectError("SOURCE_MISSING_EXISTING", {"missing_existing": len(exc.missing), "coord_downgraded": len(exc.downgraded)}) from None
    sources = DataSourceRepository(conn)
    by_source = {f.source_id: f for f in files}
    for source_id in (SOURCE_ID, STD_SOURCE_ID):
        meta = by_source[source_id]
        sources.mark_collected(source_id, meta.source_base_date or collected_on)
    files_repo = PublicFileRepository(conn)
    for meta in files:
        rows = sum(r.source_id == meta.source_id for r in extracted.rows)
        if meta.source_id == SOURCE_ID:
            raw_rows, encoding = extracted.stats.get("btc_total", 0), extracted.encoding
        else:
            raw_rows, encoding = extracted.stats.get("std_total", 0), "xlsx"
        files_repo.record(meta, job_id, row_count=raw_rows, encoding=encoding, stats={"saved": rows})
    return counts


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, CollectError):
        return exc.code
    if isinstance(exc, psycopg.Error):
        return "DB_ERROR"
    return "INTERNAL_ERROR" if isinstance(exc, Exception) else "INTERRUPTED"


def collect(conn: psycopg.Connection, btc: tuple[SourceFile, bytes], std: tuple[SourceFile, bytes], *, trigger: str = "manual",
            now: datetime | None = None) -> CollectResult:
    if not conn.autocommit:
        raise ValueError("수집은 autocommit 연결에서 실행해야 합니다.")
    if btc[0].source_id != SOURCE_ID or std[0].source_id != STD_SOURCE_ID:
        raise ValueError("원천 파일의 출처 ID가 맞지 않습니다.")
    today = (now or datetime.now(KST)).astimezone(KST).date()
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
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
            codes = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
            extracted = extract(btc, std, codes)
            stats |= extracted.stats
            with conn.transaction():
                loaded = load(conn, extracted, [btc[0], std[0]], job_id, today)
                base = btc[0].source_base_date or today
                job = jobs.mark_succeeded(job_id, len(extracted.rows), base, stats | loaded)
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
        return CollectResult(job, extracted, stats | loaded)
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=%s", DATASET)
