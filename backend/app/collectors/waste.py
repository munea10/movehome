"""DATA-04 전국생활쓰레기배출정보표준데이터 수집·정제·적재(FR-014, COMP-11).

- 원천: 공공데이터포털 15025450(표준데이터) — 실제 파일은 지방행정 인허가 데이터 개방(file.localdata.go.kr)에서 CSV로 제공.
  자동 내려받기가 막혀 있으면(403) 우회하지 않고, 사람이 공식 화면에서 받은 파일을 --file로 넣는다.
- 부산광역시 16개 구·군 행만 쓴다. 자료가 없는 구·군은 비워 두고 다른 지역 규칙으로 채우지 않는다.
- 원천 1행 = 관리구역 1곳. 배출 종류(생활·음식물·재활용·일시적 다량폐기물)마다 1행으로 나눠 저장한다.
  같은 구·군이라도 관리구역·대상지역·배출장소가 다르면 다른 규칙이다(zone_key).
- 배출요일은 '배출'(주민이 내놓는) 요일이며 수거 요일로 바꾸지 않는다. 원문(days_raw)을 그대로 두고, 요일 이름만으로 된
  확실한 표현만 days로 해석한다(격주·공휴일 제외 등 예외가 있으면 해석하지 않고 원문만 둔다). 시각도 같다.
- 반영은 한 트랜잭션. 형식 오류·부산 0건·급감·DB 오류면 기존 규칙을 그대로 둔다.
"""
import hashlib
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

import psycopg

from app.repositories import (
    CollectionJobRepository, DataSourceRepository, JobConflict, PublicFileRepository, WasteDeleteMismatch, WasteRecordConflict, WasteRuleRepository,
    WasteRuleRow, WasteRulesNotExplained,
)
from app.schemas import DISTRICTS

from . import CollectError
from .public_files import SourceFile, decode_text

logger = logging.getLogger("movehome.collector")

SOURCE_ID = "DATA-04"
DATASET = "waste"
KST = timezone(timedelta(hours=9))
_LOCK_ID = 7_201_304
OFFICIAL_PAGE = "https://www.data.go.kr/data/15025450/standard.do"
PROVIDER_PAGE = "https://file.localdata.go.kr/file/household_waste_info/info"

# 공공데이터 제공표준(생활쓰레기배출정보) 항목. 헤더는 공백을 지우고 비교한다.
F = {
    "sido": "시도명", "sigungu": "시군구명", "area": "관리구역명", "target": "관리구역대상지역명",
    "place_type": "배출장소유형", "place": "배출장소",
    "general_method": "생활쓰레기배출방법", "food_method": "음식물쓰레기배출방법", "recyclable_method": "재활용품배출방법",
    "bulk_method": "일시적다량폐기물배출방법", "bulk_place": "일시적다량폐기물배출장소",
    "general_days": "생활쓰레기배출요일", "food_days": "음식물쓰레기배출요일", "recyclable_days": "재활용품배출요일",
    "general_start": "생활쓰레기배출시작시각", "general_end": "생활쓰레기배출종료시각",
    "food_start": "음식물쓰레기배출시작시각", "food_end": "음식물쓰레기배출종료시각",
    "recyclable_start": "재활용품배출시작시각", "recyclable_end": "재활용품배출종료시각",
    "bulk_start": "일시적다량폐기물배출시작시각", "bulk_end": "일시적다량폐기물배출종료시각",
    "uncollected": "미수거일", "dept": "관리부서명", "phone": "관리부서전화번호", "base_date": "데이터기준일자",
}
REQUIRED = tuple(F.values())
# 선택 항목(제공처마다 다름). 공공데이터포털 표준 파일은 제공기관코드·제공기관명, 실제 지방행정 인허가 데이터 개방 CSV
# (2026-11-28 확인)는 개방자치단체코드·관리번호·데이터갱신구분·데이터갱신시점·최종수정시점을 준다. 앞의 이름을 먼저 쓴다.
OPTIONAL = {
    "provider_code": ("제공기관코드", "개방자치단체코드"), "provider_name": ("제공기관명",), "record_id": ("관리번호",),
    "local_gov_code": ("개방자치단체코드",),
    "update_kind": ("데이터갱신구분",), "modified_at": ("최종수정시점",),
}
# 부산 구·군 행정표준기관코드(행정표준코드관리시스템). 개방자치단체코드가 시군구명과 다르면 보류한다.
ORG_CODES = {
    "3250000": "중구", "3260000": "서구", "3270000": "동구", "3280000": "영도구", "3290000": "부산진구", "3300000": "동래구",
    "3310000": "남구", "3320000": "북구", "3330000": "해운대구", "3340000": "사하구", "3350000": "금정구", "3360000": "강서구",
    "3370000": "연제구", "3380000": "수영구", "3390000": "사상구", "3400000": "기장군",
}
TYPES = {  # waste_type → (방법, 요일, 시작, 종료) 항목 키
    "general": ("general_method", "general_days", "general_start", "general_end"),
    "food": ("food_method", "food_days", "food_start", "food_end"),
    "recyclable": ("recyclable_method", "recyclable_days", "recyclable_start", "recyclable_end"),
    "temporary_bulk": ("bulk_method", None, "bulk_start", "bulk_end"),
}
DAY_CODES = {"월": "mon", "화": "tue", "수": "wed", "목": "thu", "금": "fri", "토": "sat", "일": "sun"}
_ORDER = list(DAY_CODES)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean(value: object) -> str:
    """제어 문자·앞뒤 공백·연속 공백만 정리한다(줄바꿈은 유지, 문구는 바꾸지 않음)."""
    text = unicodedata.normalize("NFC", str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in _CONTROL.sub("", text).split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _opt(value: str) -> str | None:
    return value or None


def parse_days(raw: str) -> tuple[list[str], bool]:
    """(요일 코드, 해석 여부). '월,수,금'·'월+수+금'·'월~금'·'매일'·'월요일 수요일' 같이 요일만 있는 표현만 해석한다."""
    text = re.sub(r"\s+", "", clean(raw))
    if not text:
        return [], False
    if text in ("매일", "월~일", "월-일", "월요일~일요일"):
        return [DAY_CODES[d] for d in _ORDER], True
    text = text.replace("요일", "")
    days: list[str] = []
    for part in re.split(r"[,+/·ㆍ、]|및", text):
        if not part:
            continue
        rng = re.fullmatch(r"([월화수목금토일])[~\-]([월화수목금토일])", part)
        if rng:
            a, b = _ORDER.index(rng.group(1)), _ORDER.index(rng.group(2))
            if a == b:
                return [], False
            # '일~목'처럼 일요일에서 시작하는 범위는 주를 넘어 이어진다(일·월·화·수·목).
            days.extend(_ORDER[a:b + 1] if a < b else _ORDER[a:] + _ORDER[:b + 1])
        elif re.fullmatch(r"[월화수목금토일]+", part) and len(set(part)) == len(part):
            days.extend(part)
        else:
            return [], False  # 격주·공휴일·특정 주차 등 예외 문구가 있으면 해석하지 않는다.
    if len(set(days)) != len(days):
        return [], False
    return [DAY_CODES[d] for d in sorted(days, key=_ORDER.index)], True


def parse_time(raw: str) -> time | None:
    """'18:00'·'1800'·'18:00:00'·'18시'·'18시30분'. 24:00·범위 밖·그 밖의 표현은 None(원문은 따로 보존)."""
    text = re.sub(r"\s+", "", clean(raw))
    match = re.fullmatch(r"(\d{1,2}):?(\d{2})(?::(\d{2}))?", text) or re.fullmatch(r"(\d{1,2})시(?:(\d{1,2})분)?", text)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def parse_date(raw: str) -> date | None:
    text = clean(raw)
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y.%m.%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_timestamp(raw: str) -> datetime | None:
    text = clean(raw)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def busan_sido(value: str) -> bool:
    return re.sub(r"\s+", "", value) in ("부산광역시", "부산시", "부산")


def district_name(sigungu: str) -> str | None:
    text = re.sub(r"\s+", "", sigungu)
    text = re.sub(r"^부산(?:광역)?시", "", text)
    return text if text in DISTRICTS else None


def _norm_header(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", value.replace("﻿", "")))


@dataclass
class Extracted:
    rows: list[WasteRuleRow]
    stats: dict[str, int]
    reasons: Counter = field(default_factory=Counter)
    by_district: Counter = field(default_factory=Counter)  # 구·군 이름 → 저장 관리구역 수
    missing_districts: list[str] = field(default_factory=list)
    max_row_date: date | None = None
    encoding: str | None = None
    deleted_ids: list[tuple[str, str]] = field(default_factory=list)  # 원천이 D로 표시한 (관리번호, 구·군 코드)


def read_table(content: bytes) -> tuple[list[dict[str, str]], str, int, set[str]]:
    """(행 목록, 인코딩, 열 개수 오류 행 수, 파일에 있는 선택 항목 키). 필수 헤더가 없으면 SOURCE_FORMAT."""
    import csv
    import io

    text, encoding = decode_text(content)
    try:
        table = [r for r in csv.reader(io.StringIO(text, newline=""), strict=True) if any(c.strip() for c in r)]
    except csv.Error:
        raise CollectError("SOURCE_FORMAT") from None
    if not table:
        raise CollectError("SOURCE_EMPTY")
    header = [_norm_header(h) for h in table[0]]
    missing = [name for name in REQUIRED if name not in header]
    if missing or len(set(header)) != len(header):
        raise CollectError("SOURCE_FORMAT", {"missing_headers": len(missing)})
    ix = {key: header.index(name) for key, name in F.items()}
    for key, names in OPTIONAL.items():
        found = next((header.index(n) for n in names if n in header), None)
        if found is not None:
            ix[key] = found
    rows, bad = [], 0
    for raw in table[1:]:
        if len(raw) != len(header):  # 열 누락·초과 = 구조 손상(열이 있고 값만 빈 것과 다름)
            bad += 1
            continue
        rows.append({key: raw[ix[key]] if key in ix else "" for key in (*F, *OPTIONAL)})
    return rows, encoding, bad, {k for k in OPTIONAL if k in ix}


def _zone_key(district_code: str, area: str, target: str, place_type: str, place: str) -> str:
    return hashlib.sha256("\x1f".join((district_code, area, target, place_type, place)).encode("utf-8")).hexdigest()


_RECORD_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
UPDATE_KINDS = {"", "I", "U", "D"}  # 데이터갱신구분: I 신규·U 수정·D 삭제(지방행정 인허가 데이터 개방)


def extract(content: bytes, district_codes: dict[str, str]) -> Extracted:
    """검증을 모두 통과한 파일만 Extracted를 돌려준다. 허용 오차 없음(한 행이라도 손상·불일치·충돌이면 CollectError).

    - 정상 제외(부산 밖): 시도명이 있고 부산이 아니며, 개방자치단체코드도 부산 구·군 코드가 아닌 행.
    - D(원천 삭제 표시) 행: 검증(관리번호·구·군·코드)은 똑같이 하고 규칙으로 쓰지 않는다. 관리번호는 deleted_ids로 돌려준다.
    - 같은 내용의 반복 행만 하나로 합친다. 같은 관리번호가 다른 관리구역에 쓰이거나, 같은 관리구역에 내용·관리번호가 다른 행이 있으면 실패.
    """
    rows, encoding, bad_columns, optional = read_table(content)
    stats: Counter = Counter(total=len(rows) + bad_columns, column_count_errors=bad_columns)
    if bad_columns:
        raise CollectError("SOURCE_PARTIAL", dict(stats))
    has_ids, has_local_code = "record_id" in optional, "local_gov_code" in optional
    reasons: Counter = Counter()
    candidates: list[tuple[str, dict[str, str], str]] = []  # (zone_key, 정리한 행, 구·군)
    deleted_ids: dict[str, str] = {}  # D 관리번호 → 그 행의 구·군 코드
    for raw in rows:
        row = {k: clean(v) for k, v in raw.items()}
        local_district = ORG_CODES.get(row["local_gov_code"]) if has_local_code else None
        if not busan_sido(row["sido"]):
            if not row["sido"]:
                reasons["required_blank"] += 1  # 시도명 누락은 '부산 밖'이 아니라 손상
            elif local_district is not None:
                reasons["region_code_mismatch"] += 1  # 부산 구·군 코드인데 시도가 다름
            continue
        stats["busan"] += 1
        kind = row["update_kind"].upper()
        if kind not in UPDATE_KINDS:
            reasons["bad_update_kind"] += 1
            continue
        if has_ids and not _RECORD_ID.fullmatch(row["record_id"]):
            reasons["bad_record_id"] += 1
            continue
        name = district_name(row["sigungu"])
        if name is None:
            reasons["unknown_district"] += 1
            continue
        if has_local_code and local_district != name:
            reasons["region_code_mismatch"] += 1  # 개방자치단체코드가 없거나 다른 구·군 코드
            continue
        provider_district = district_name(row["provider_name"]) or (None if has_local_code else ORG_CODES.get(row["provider_code"]))
        if provider_district is not None and provider_district != name:
            reasons["provider_mismatch"] += 1
            continue
        if kind == "D":
            stats["deleted_in_source"] += 1
            if has_ids:
                if deleted_ids.get(row["record_id"], district_codes[name]) != district_codes[name]:
                    reasons["record_id_conflict"] += 1  # 같은 관리번호의 D가 서로 다른 구·군에
                deleted_ids[row["record_id"]] = district_codes[name]
            continue
        if not row["area"]:
            reasons["required_blank"] += 1
            continue
        if not any(row[TYPES[t][0]] or (TYPES[t][1] and row[TYPES[t][1]]) or row[TYPES[t][2]] for t in TYPES):
            reasons["no_rule"] += 1
            continue
        key = _zone_key(district_codes[name], row["area"], row["target"], row["place_type"], row["place"])
        candidates.append((key, row, name))

    by_key: dict[str, list[tuple[dict[str, str], str]]] = {}
    for key, row, name in candidates:
        by_key.setdefault(key, []).append((row, name))
    if has_ids:
        zones_of_id: dict[str, set[str]] = {}
        for key, row, _ in candidates:
            zones_of_id.setdefault(row["record_id"], set()).add(key)
        reasons["record_id_conflict"] += sum(1 for keys in zones_of_id.values() if len(keys) > 1)
        reasons["record_id_conflict"] += len(set(deleted_ids) & set(zones_of_id))  # 같은 관리번호가 삭제와 신규·수정에 동시에
    out: list[WasteRuleRow] = []
    by_district: Counter = Counter()
    max_date: date | None = None
    for key, items in by_key.items():
        if len({tuple(sorted(r.items())) for r, _ in items}) > 1:
            reasons["conflicting_zone"] += len(items)  # 같은 관리구역에 내용 또는 관리번호가 다른 행
            continue
        stats["duplicates"] += len(items) - 1
        row, name = items[0]
        base = parse_date(row["base_date"])
        if row["base_date"] and base is None:
            reasons["bad_base_date"] += 1
        if base and (max_date is None or base > max_date):
            max_date = base
        by_district[name] += 1
        for waste_type, (m, d, s, e) in TYPES.items():
            method, days_raw = row[m], row[d] if d else ""
            start_raw, end_raw = row[s], row[e]
            if not (method or days_raw or start_raw or end_raw):
                continue
            days, parsed = parse_days(days_raw)
            stats["days_unparsed"] += bool(days_raw) and not parsed
            start, end = parse_time(start_raw), parse_time(end_raw)
            stats["time_unparsed"] += (bool(start_raw) and start is None) + (bool(end_raw) and end is None)
            # 일시적 다량폐기물은 자기 배출장소 항목만 쓴다(비어 있으면 일반 배출장소로 대신하지 않음).
            place = row["bulk_place"] if waste_type == "temporary_bulk" else row["place"]
            out.append(WasteRuleRow(
                zone_key=key, district_code=district_codes[name], sido_name=row["sido"], sigungu_name=row["sigungu"],
                management_area=row["area"], target_area=_opt(row["target"]), place_type=_opt(row["place_type"]), place=_opt(place),
                waste_type=waste_type, method=_opt(method), days=days, days_raw=_opt(days_raw), days_parsed=parsed,
                start_time=start, end_time=end, start_time_raw=_opt(start_raw), end_time_raw=_opt(end_raw),
                uncollected_days=_opt(row["uncollected"]), department=_opt(row["dept"]), department_phone=_opt(row["phone"]),
                provider_code=_opt(row["provider_code"]), provider_name=_opt(row["provider_name"]), base_date=base, source_id=SOURCE_ID,
                source_record_id=_opt(row["record_id"]), source_modified_at=parse_timestamp(row["modified_at"]),
            ))
            stats[f"type_{waste_type}"] += 1
    stats |= {f"held_{k}": v for k, v in reasons.items()}
    stats["held"] = sum(reasons.values())
    stats["zones"] = sum(by_district.values())
    stats["rules"] = len(out)
    stats["districts_with_data"] = len(by_district)
    if stats["held"]:
        code = ("REGION_CODE_MISMATCH" if reasons["region_code_mismatch"] else
                "RECORD_ID_CONFLICT" if reasons["record_id_conflict"] else "SOURCE_INVALID")
        raise CollectError(code, dict(stats))
    if stats["busan"] == 0:
        raise CollectError("SOURCE_NO_BUSAN", dict(stats))
    missing = [d for d in DISTRICTS if d not in by_district]
    return Extracted(out, dict(stats), reasons, by_district, missing, max_date, encoding, sorted(deleted_ids.items()))


@dataclass(frozen=True)
class CollectResult:
    job: dict
    extracted: Extracted
    stats: dict[str, int]


def load(conn: psycopg.Connection, extracted: Extracted, meta: SourceFile, job_id, collected_on: date,
         mode: str = "snapshot") -> dict[str, int]:
    """한 트랜잭션 안에서 호출한다. 삭제는 검증된 D 관리번호뿐(WasteRuleRepository.replace_all 참고)."""
    repo = WasteRuleRepository(conn)
    try:
        counts = repo.replace_all(SOURCE_ID, extracted.rows, mode=mode, deleted_ids=extracted.deleted_ids)
    except WasteRecordConflict:
        raise CollectError("RECORD_ID_CONFLICT") from None
    except WasteDeleteMismatch:
        raise CollectError("DELETE_REGION_MISMATCH") from None
    except WasteRulesNotExplained as exc:
        raise CollectError("SOURCE_MISSING_EXISTING", {"missing_existing": exc.rules, "missing_districts": exc.districts}) from None
    # 출처 기준일 = 반영 뒤 실제 저장된 전체 규칙의 최신 기준일(이번 파일만의 기준일이 아님).
    stored = repo.stored_base_date(SOURCE_ID)
    DataSourceRepository(conn).mark_collected(SOURCE_ID, stored or meta.source_base_date or collected_on)
    PublicFileRepository(conn).record(meta, job_id, row_count=extracted.stats["total"], encoding=extracted.encoding,
                                      stats={"busan": extracted.stats["busan"], "zones": extracted.stats["zones"], "rules": len(extracted.rows),
                                             "mode_incremental": int(mode == "incremental")})
    return counts


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, CollectError):
        return exc.code
    if isinstance(exc, psycopg.Error):
        return "DB_ERROR"
    return "INTERNAL_ERROR" if isinstance(exc, Exception) else "INTERRUPTED"


def collect(conn: psycopg.Connection, source: tuple[SourceFile, bytes], *, trigger: str = "manual", now: datetime | None = None,
            mode: str = "snapshot") -> CollectResult:
    if mode not in ("snapshot", "incremental"):
        raise ValueError("mode must be snapshot or incremental")
    if not conn.autocommit:
        raise ValueError("수집은 autocommit 연결에서 실행해야 합니다.")
    meta, content = source
    if meta.source_id != SOURCE_ID:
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
            extracted = extract(content, codes)
            stats |= extracted.stats
            with conn.transaction():
                loaded = load(conn, extracted, meta, job_id, today, mode)
                base = meta.source_base_date or extracted.max_row_date or today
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
