"""DATA-02 대체 경로: 실거래가 공개시스템 아파트(전월세) CSV 수집·행정동 연결·통계(내부 개발·검증용).

이 경로는 DATA-02 원래 요구사항(국토교통부 XML Open API·월별 자동 수집, collectors/rent.py)을 대신하지 않는다.
API 자료(apt_rent_*)와 CSV 자료(apt_rent_csv_*)는 다른 표에 두고 합산하지 않는다.

CSV(2026-11-28 실제 파일 확인): CP949, 안내문·검색조건 뒤 21열 머리글. 원천 행 번호 NO가 1부터 끊김 없이 이어져야 완전한 파일로 본다.
- 모든 열이 같은 행도 서로 다른 계약일 수 있으므로(동·호가 없음) 삭제하지 않고 행 번호로 모두 보존한다.
- 같은 파일(SHA-256)을 다시 적재하면 아무것도 바꾸지 않는다. 새 파일은 새 스냅숏이 되고 이전 스냅숏은 지우지 않고 superseded로 둔다.
  통계는 활성 스냅숏 하나로만 만든다(스냅숏끼리 합산하지 않음).

행정동 연결(공식 근거만, 한 거래 = 많아야 한 행정동)
1) 법정동 이름 → 행정안전부 법정동 코드(KIKcd_B, 같은 구·군·같은 이름, 현재 유효).
2) 그 법정동이 행정동 하나에만 속하면(KIKmix) 그 행정동. 주소 DB에서 같은 지번을 찾으면 행정동이 같은지 확인하고 다르면 미확정.
3) 여러 행정동에 걸치면 도로명주소 한글 전체분의 지번·관련지번 → 건물의 행정동 코드. 후보가 정확히 하나이고 공식 관할 관계에 있을 때만.
4) 행정동·법정동·관할 관계의 생성일이 계약일보다 늦으면(행정구역 변경 가능성) 확정하지 않는다.
"""
import csv
import hashlib
import io
import logging
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import psycopg

from app.repositories import CollectionJobRepository, DataSourceRepository, JobConflict

from . import CollectError
from .rent import MIN_SAMPLE, sample_level

logger = logging.getLogger("movehome.collector")

SOURCE_ID, DATASET = "DATA-02-CSV", "rent_csv"
KST = timezone(timedelta(hours=9))
_LOCK_ID = 7_201_408
HEADER = ("NO", "시군구", "번지", "본번", "부번", "단지명", "전월세구분", "전용면적(㎡)", "계약년월", "계약일", "보증금(만원)", "월세금(만원)",
          "층", "건축년도", "도로명", "계약기간", "계약구분", "갱신요구권 사용", "종전계약 보증금(만원)", "종전계약 월세(만원)", "주택유형")
_PERIOD = re.compile(r"계약일자\s*:\s*(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})")
_JIBUN = re.compile(r"(산)?(\d+)(?:-(\d+))?")
_TYPES = {"전세": "jeonse", "월세": "monthly"}


# ── 행정안전부 코드(행정동·법정동·관할 관계) ──
def _fixed(raw: bytes) -> list[dict[str, str]]:
    lines = raw.split(b"\n")
    starts, pos = [], 0
    for token in lines[0].rstrip(b"\r").split(b" "):
        if token:
            starts.append((token.decode("cp949"), pos))
        pos += len(token) + 1
    cols = [(n, s, starts[i + 1][1] if i + 1 < len(starts) else 10_000) for i, (n, s) in enumerate(starts)]
    return [{n: line.rstrip(b"\r")[s:e].decode("cp949").strip() for n, s, e in cols} for line in lines[1:] if line.strip()]


def _ymd(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%Y%m%d").date() if text else None
    except ValueError:
        return None


@dataclass
class Codes:
    base_date: date
    file_name: str
    admin_created: dict[str, date | None]  # 현재 유효 부산 행정동 → 생성일
    legal_by_name: dict[tuple[str, str], str]  # (구·군 코드, '읍면동[ 동리]') → 법정동 코드
    legal_created: dict[str, date | None]
    relations: dict[str, dict[str, date | None]]  # 법정동 코드 → {행정동 코드: 관계 생성일}


def load_codes(jscode_zip: Path) -> Codes:
    match = re.search(r"jscode(\d{8})", jscode_zip.name)
    base = _ymd(match.group(1)) if match else None
    if base is None:
        raise CollectError("SOURCE_FORMAT", {"code_file_name": 1})
    z = zipfile.ZipFile(jscode_zip)
    names = {n.split(".")[0]: n for n in z.namelist() if not n.endswith(".xlsx")}
    if not {"KIKcd_H", "KIKcd_B", "KIKmix"} <= set(names):
        raise CollectError("SOURCE_FORMAT", {"code_files_missing": 1})
    active = lambda r: not r["말소일자"]  # noqa: E731
    admin = {r["행정동코드"]: _ymd(r["생성일자"]) for r in _fixed(z.read(names["KIKcd_H"]))
             if r["행정동코드"].startswith("26") and r["행정동코드"][5:] != "00000" and active(r)}
    legal_by_name, legal_created = {}, {}
    for r in _fixed(z.read(names["KIKcd_B"])):
        code = r["법정동코드"]
        if code.startswith("26") and code[5:] != "00000" and active(r):
            legal_by_name[(code[:5], " ".join(x for x in (r["읍면동명"], r["동리명"]) if x))] = code
            legal_created[code] = _ymd(r["생성일자"])
    relations: dict[str, dict[str, date | None]] = defaultdict(dict)
    for r in _fixed(z.read(names["KIKmix"])):
        h, b = r["행정동코드"], r["법정동코드"]
        if active(r) and h in admin and b in legal_created:
            relations[b][h] = _ymd(r["생성일자"])
    if not admin or not relations:
        raise CollectError("SOURCE_EMPTY", {"codes": 0})
    return Codes(base, jscode_zip.name, admin, legal_by_name, legal_created, dict(relations))


# ── 도로명주소 한글 전체분(부산) ──
@dataclass
class AddressIndex:
    file_name: str
    sha256: str
    base_month: date
    parcels: dict[tuple[str, bool, int, int], set[str]]  # (법정동 코드, 산, 본번, 부번) → 행정동 코드들
    stats: dict[str, int]


def load_addresses(zip_path: Path, codes: Codes) -> AddressIndex:
    """rnaddrkor_busan(24열: 관리번호·법정동코드·…·산여부·지번본번·지번부번·…·행정동코드·행정동명·…)과 jibun_rnaddrkor_busan(관련지번 14열)."""
    match = re.match(r"(\d{6})_", zip_path.name)
    if not match:
        raise CollectError("SOURCE_FORMAT", {"address_file_name": 1})
    base = date(int(match.group(1)[:4]), int(match.group(1)[4:]), 1)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    z = zipfile.ZipFile(zip_path)
    main = z.read("rnaddrkor_busan.txt").decode("cp949").splitlines()
    related = z.read("jibun_rnaddrkor_busan.txt").decode("cp949").splitlines()
    stats = Counter()
    admin_by_building: dict[str, str] = {}
    parcels: dict[tuple, set[str]] = defaultdict(set)
    for line in main:
        if not line.strip():
            continue  # 빈 줄(파일 끝 등)은 건너뛴다
        f = line.split("|")
        if len(f) != 24:
            raise CollectError("SOURCE_FORMAT", {"address_bad_width": 1})
        stats["buildings"] += 1
        admin = f[14]
        if not re.fullmatch(r"26\d{8}", admin):
            stats["buildings_without_admin"] += 1
            continue
        if admin not in codes.admin_created:
            stats["buildings_inactive_admin"] += 1  # 코드 파일 기준 현재 행정동이 아니다(기준일 차이 등): 후보로 쓰지 않는다.
            continue
        admin_by_building[f[0]] = admin
        parcels[(f[1], f[6] == "1", int(f[7]), int(f[8] or 0))].add(admin)
    for line in related:
        if not line.strip():
            continue
        f = line.split("|")
        if len(f) != 14:
            raise CollectError("SOURCE_FORMAT", {"related_bad_width": 1})
        stats["related_lots"] += 1
        admin = admin_by_building.get(f[0])
        if admin:
            parcels[(f[1], f[6] == "1", int(f[7]), int(f[8] or 0))].add(admin)
    stats["parcels"] = len(parcels)
    stats["parcels_multi_admin"] = sum(len(v) > 1 for v in parcels.values())
    return AddressIndex(zip_path.name, digest, base, dict(parcels), dict(stats))


def check_address_columns(zip_path: Path, codes: Codes) -> dict[str, int]:
    """열 의미 확인: 행정동코드·행정동명 열이 공식 행정동 코드와 맞는 비율(레이아웃 문서와 별도로 값으로 확인)."""
    rows = zipfile.ZipFile(zip_path).read("rnaddrkor_busan.txt").decode("cp949").splitlines()
    out = Counter()
    for line in rows:
        f = line.split("|")
        out["rows"] += 1
        out["admin_code_active"] += f[14] in codes.admin_created
        out["legal_code_active"] += f[1] in codes.legal_created
    return dict(out)


# ── CSV ──
@dataclass(frozen=True)
class CsvRow:
    row_no: int
    district_code: str
    legal_dong_name: str
    legal_dong_code: str | None
    jibun: str
    mountain: bool
    main_no: int | None
    sub_no: int | None
    apartment_name: str
    housing_type: str
    type_conflict: bool
    area_m2: Decimal
    contract_month: date
    contract_date: date
    deposit_manwon: int
    monthly_rent_manwon: int
    floor: int | None
    build_year: int | None
    road_name: str | None
    contract_term: str | None
    contract_type: str | None
    renewal_right_used: bool | None
    prev_deposit_manwon: int | None
    prev_monthly_rent_manwon: int | None


@dataclass
class ParsedCsv:
    file_name: str
    sha256: str
    encoding: str
    downloaded_at: datetime | None
    period: tuple[date, date]
    rows: list[CsvRow]
    identical_rows: int
    stats: dict[str, int] = field(default_factory=dict)


def _amount(text: str) -> int:
    value = text.replace(",", "").strip()
    if not re.fullmatch(r"\d+", value):
        raise ValueError("amount")
    return int(value)


def _optional_amount(text: str) -> int | None:
    return None if text.strip() in ("", "-") else _amount(text)


def parse_csv(path: Path, districts: dict[str, str], codes: Codes) -> ParsedCsv:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise CollectError("SOURCE_FORMAT", {"bad_encoding": 1})
    lines = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith('"NO"'))
    except StopIteration:
        raise CollectError("SOURCE_FORMAT", {"no_header": 1}) from None
    preamble = "\n".join(lines[:start])
    period = _PERIOD.search(preamble)
    if not period or "실거래구분 : 아파트(전월세)" not in preamble or "시도 : 부산광역시" not in preamble:
        raise CollectError("SOURCE_FORMAT", {"preamble": 1})
    period_start, period_end = (date.fromisoformat(p) for p in period.groups())
    reader = csv.reader(io.StringIO("\n".join(lines[start:])))
    if tuple(next(reader)) != HEADER:
        raise CollectError("SOURCE_FORMAT", {"header": 1})
    rows: list[CsvRow] = []
    stats = Counter()
    for expected_no, values in enumerate(reader, 1):
        if len(values) != len(HEADER):
            raise CollectError("SOURCE_PARTIAL", {"bad_width_row": expected_no})
        r = dict(zip(HEADER, values))
        if r["NO"] != str(expected_no):
            raise CollectError("SOURCE_PARTIAL", {"row_number_gap": expected_no})  # 중간이 빠지거나 순서가 바뀐 파일
        words = r["시군구"].split()
        if len(words) < 3 or words[0] != "부산광역시" or words[1] not in districts:
            raise CollectError("SOURCE_BAD_RESPONSE", {"not_busan_row": expected_no})
        if r["전월세구분"] not in _TYPES or r["주택유형"] != "아파트":
            raise CollectError("SOURCE_BAD_RESPONSE", {"bad_type_row": expected_no})
        try:
            month = datetime.strptime(r["계약년월"], "%Y%m").date()
            contract = month.replace(day=int(r["계약일"]))
            deposit, rent = _amount(r["보증금(만원)"]), _amount(r["월세금(만원)"])
            area = Decimal(r["전용면적(㎡)"])
            floor = int(r["층"]) if r["층"].strip() else None
            build_year = int(r["건축년도"]) if r["건축년도"].strip() else None
            prev_dep, prev_rent = _optional_amount(r["종전계약 보증금(만원)"]), _optional_amount(r["종전계약 월세(만원)"])
        except (ValueError, InvalidOperation):
            raise CollectError("SOURCE_BAD_TYPE", {"bad_value_row": expected_no}) from None
        if not period_start <= contract <= period_end or not 0 < area < 1000:
            raise CollectError("SOURCE_BAD_RESPONSE", {"out_of_range_row": expected_no})
        housing = _TYPES[r["전월세구분"]]
        conflict = (housing == "monthly") != (rent > 0)
        stats["type_conflict"] += conflict
        jibun = _JIBUN.fullmatch(r["번지"].strip())
        district_code = districts[words[1]]
        legal_name = " ".join(words[2:])
        legal_code = codes.legal_by_name.get((district_code, legal_name))
        stats["legal_unmatched"] += legal_code is None
        rows.append(CsvRow(
            row_no=expected_no, district_code=district_code, legal_dong_name=legal_name, legal_dong_code=legal_code,
            jibun=r["번지"].strip(), mountain=bool(jibun and jibun.group(1)), main_no=int(jibun.group(2)) if jibun else None,
            sub_no=int(jibun.group(3) or 0) if jibun else None, apartment_name=r["단지명"].strip(), housing_type=housing,
            type_conflict=conflict, area_m2=area, contract_month=month, contract_date=contract, deposit_manwon=deposit,
            monthly_rent_manwon=rent, floor=floor, build_year=build_year, road_name=r["도로명"].strip() or None,
            contract_term=None if r["계약기간"].strip() in ("", "-") else r["계약기간"].strip(),
            contract_type={"신규": "new", "갱신": "renewal"}.get(r["계약구분"].strip()),
            renewal_right_used={"사용": True}.get(r["갱신요구권 사용"].strip()),
            prev_deposit_manwon=prev_dep, prev_monthly_rent_manwon=prev_rent,
        ))
    if not rows:
        raise CollectError("SOURCE_EMPTY")
    content = Counter(tuple(v for k, v in vars(row).items() if k != "row_no") for row in rows)
    identical = sum(n for n in content.values() if n > 1)
    match = re.search(r"_(\d{14})\.csv$", path.name)
    downloaded = datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(tzinfo=KST) if match else None
    stats |= {"rows": len(rows), "jeonse": sum(r.housing_type == "jeonse" for r in rows), "monthly": sum(r.housing_type == "monthly" for r in rows),
              "identical_rows": identical, "non_numeric_jibun": sum(r.main_no is None for r in rows)}
    return ParsedCsv(path.name, digest, encoding, downloaded, (period_start, period_end), rows, identical, dict(stats))


# ── 행정동 연결 ──
def _changed_after(contract: date, *dates: date | None) -> bool:
    return any(d is not None and d > contract for d in dates)


def link(row: CsvRow, codes: Codes, addresses: AddressIndex | None) -> tuple[str | None, str | None, str | None]:
    """(행정동 코드, 방법, 미확정 사유). 확정하지 못하면 코드·방법 None, 사유 있음."""
    if row.legal_dong_code is None:
        return None, None, "legal_dong_unmatched"
    relations = codes.relations.get(row.legal_dong_code, {})
    if not relations:
        return None, None, "no_admin_relation"
    candidates_from_address = None
    if addresses is not None and row.main_no is not None:
        candidates_from_address = addresses.parcels.get((row.legal_dong_code, row.mountain, row.main_no, row.sub_no))
    if len(relations) == 1:
        admin = next(iter(relations))
        if candidates_from_address and candidates_from_address != {admin}:
            return None, None, "relation_address_conflict"  # 공식 관할 관계와 주소 DB가 엇갈린다
        method = "relation_unique"
    else:
        if addresses is None:
            return None, None, "multi_admin_no_address_db"
        if row.main_no is None:
            return None, None, "multi_admin_non_numeric_jibun"
        if not candidates_from_address:
            return None, None, "multi_admin_parcel_not_found"
        if len(candidates_from_address) > 1:
            return None, None, "multi_admin_parcel_ambiguous"
        admin = next(iter(candidates_from_address))
        if admin not in relations:
            return None, None, "address_admin_outside_relation"
        method = "address_db"
    if _changed_after(row.contract_date, codes.admin_created.get(admin), codes.legal_created.get(row.legal_dong_code), relations[admin]):
        return None, None, "admin_changed_after_contract"
    return admin, method, None


# ── 적재·통계 ──
@dataclass(frozen=True)
class CsvResult:
    job: dict
    parsed: ParsedCsv
    stats: dict[str, int]


_COLUMNS = ("row_no", "district_code", "legal_dong_name", "legal_dong_code", "jibun", "mountain", "main_no", "sub_no", "apartment_name",
            "housing_type", "type_conflict", "area_m2", "contract_month", "contract_date", "deposit_manwon", "monthly_rent_manwon", "floor",
            "build_year", "road_name", "contract_term", "contract_type", "renewal_right_used", "prev_deposit_manwon", "prev_monthly_rent_manwon")
_AREA_BAND = "CASE WHEN area_m2 <= 60 THEN 'le60' WHEN area_m2 <= 85 THEN '60to85' ELSE 'gt85' END"


def compute_stats(conn: psycopg.Connection, file_id: int, period: tuple[date, date], now: datetime) -> int:
    """활성 스냅숏 통계를 다시 만든다(한 트랜잭션 안). 구분 충돌 행은 빼고, 행정동 통계는 연결된 거래만 쓴다."""
    conn.execute("DELETE FROM apt_rent_csv_stats WHERE file_id = %s", (file_id,))
    groups = conn.execute(
        f"""
        WITH base AS (
            SELECT district_code, legal_dong_name, admin_dong_code, housing_type, contract_type, deposit_manwon, monthly_rent_manwon,
                   contract_date, {_AREA_BAND} AS band
            FROM apt_rent_csv_transactions WHERE file_id = %(f)s AND NOT type_conflict
        ), expanded AS (
            SELECT b.*, cs.contract_scope, ab.area_band, sc.scope,
                   CASE sc.scope WHEN 'district' THEN '' WHEN 'legal_dong' THEN b.legal_dong_name ELSE b.admin_dong_code END AS area_key
            FROM base b
            CROSS JOIN (VALUES ('all'), ('new')) cs(contract_scope)
            CROSS JOIN LATERAL (VALUES ('all'), (b.band)) ab(area_band)
            CROSS JOIN (VALUES ('district'), ('legal_dong'), ('admin_dong')) sc(scope)
            WHERE (cs.contract_scope = 'all' OR b.contract_type = 'new') AND (sc.scope <> 'admin_dong' OR b.admin_dong_code IS NOT NULL)
        )
        SELECT scope, district_code, area_key, housing_type, contract_scope, area_band, count(*) AS n,
               avg(deposit_manwon) AS dep_avg, avg(monthly_rent_manwon) AS mon_avg,
               percentile_cont(ARRAY[0.25, 0.5, 0.75]) WITHIN GROUP (ORDER BY deposit_manwon) AS dep,
               percentile_cont(ARRAY[0.25, 0.5, 0.75]) WITHIN GROUP (ORDER BY monthly_rent_manwon) AS mon,
               max(contract_date) AS latest
        FROM expanded GROUP BY scope, district_code, area_key, housing_type, contract_scope, area_band
        """,
        {"f": file_id},
    ).fetchall()
    # 행정동에 속할 수도 있지만 확정하지 못한 같은 유형 거래 수(그 거래 법정동의 관할 행정동 모두에 '가능성'으로 센다. 통계에는 넣지 않음).
    possible = Counter()
    for r in conn.execute(
        """SELECT l.admin_code, t.housing_type, t.contract_type, count(*) AS n FROM apt_rent_csv_transactions t
           JOIN apt_rent_csv_relations l ON l.file_id = t.file_id AND l.legal_code = t.legal_dong_code
           WHERE t.file_id = %s AND t.admin_dong_code IS NULL AND NOT t.type_conflict GROUP BY 1, 2, 3""",
        (file_id,),
    ).fetchall():
        possible[(r["admin_code"], r["housing_type"], "all")] += r["n"]
        if r["contract_type"] == "new":
            possible[(r["admin_code"], r["housing_type"], "new")] += r["n"]
    rows = []
    for g in groups:
        level = sample_level(g["n"])
        hide, monthly = level == "insufficient", g["housing_type"] == "monthly"

        def q(values, i, show=True):
            return None if hide or not show or values is None else round(Decimal(str(values[i])), 1)

        def avg(value, show=True):
            return None if hide or not show or value is None else Decimal(value).quantize(Decimal("0.1"), ROUND_HALF_UP)

        rows.append({
            "file_id": file_id, "scope": g["scope"], "district_code": g["district_code"], "area_key": g["area_key"],
            "housing_type": g["housing_type"], "contract_scope": g["contract_scope"], "area_band": g["area_band"],
            "sample_count": g["n"], "sample_level": level, "deposit_avg": avg(g["dep_avg"]), "monthly_avg": avg(g["mon_avg"], monthly),
            "deposit_median": q(g["dep"], 1), "monthly_median": q(g["mon"], 1, monthly), "deposit_p25": q(g["dep"], 0), "deposit_p75": q(g["dep"], 2),
            "monthly_p25": q(g["mon"], 0, monthly), "monthly_p75": q(g["mon"], 2, monthly),
            "possible_unlinked": possible[(g["area_key"], g["housing_type"], g["contract_scope"])] if g["scope"] == "admin_dong" else None,
            "window_start": period[0], "window_end": period[1], "latest_contract": g["latest"], "computed_at": now,
        })
    with conn.cursor() as cur:
        cur.executemany(
            f"""INSERT INTO apt_rent_csv_stats ({", ".join(rows[0])}) VALUES ({", ".join(f"%({k})s" for k in rows[0])})""", rows,
        ) if rows else None
    return len(rows)


def load(conn: psycopg.Connection, parsed: ParsedCsv, codes: Codes, addresses: AddressIndex | None, job_id, now: datetime) -> dict[str, int]:
    """한 트랜잭션 안에서 호출. 같은 파일이 이미 있으면 아무것도 바꾸지 않는다. 새 파일은 새 스냅숏으로 넣고 활성화한다(이전 스냅숏은 보존)."""
    existing = conn.execute("SELECT id, status FROM apt_rent_csv_files WHERE sha256 = %s", (parsed.sha256,)).fetchone()
    if existing and existing["status"] == "active":
        return {"unchanged_file": 1, "inserted_rows": 0}
    if existing:
        raise CollectError("SNAPSHOT_SUPERSEDED", {"file_id": existing["id"]})  # 이전 파일로 되돌리기는 사람이 확인한 뒤 별도로
    conn.execute("UPDATE apt_rent_csv_files SET status = 'superseded' WHERE status = 'active'")
    file_id = conn.execute(
        """INSERT INTO apt_rent_csv_files (file_name, sha256, encoding, downloaded_at, period_start, period_end, row_count, identical_rows,
               code_file, code_base_date, address_file, address_base_month, address_sha256, status, job_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s) RETURNING id""",
        (parsed.file_name, parsed.sha256, parsed.encoding, parsed.downloaded_at, parsed.period[0], parsed.period[1], len(parsed.rows),
         parsed.identical_rows, codes.file_name, codes.base_date, addresses.file_name if addresses else None,
         addresses.base_month if addresses else None, addresses.sha256 if addresses else None, job_id),
    ).fetchone()["id"]
    reasons, methods = Counter(), Counter()
    values = []
    for row in parsed.rows:
        admin, method, reason = link(row, codes, addresses)
        reasons[reason or "linked"] += 1
        methods[method] += method is not None
        values.append((file_id, *[getattr(row, c) for c in _COLUMNS], admin, method, reason))
    with conn.cursor() as cur:
        cur.executemany(
            f"""INSERT INTO apt_rent_csv_transactions (file_id, {", ".join(_COLUMNS)}, admin_dong_code, link_method, unresolved_reason)
                VALUES ({", ".join(["%s"] * (len(_COLUMNS) + 4))})""",
            values,
        )
        # 이 스냅숏에서 쓴 공식 관할 관계(통계의 '확정 못 한 가능 거래 수' 계산용). 코드 파일과 함께 바뀌므로 스냅숏에 묶는다.
        cur.executemany(
            "INSERT INTO apt_rent_csv_relations (file_id, legal_code, admin_code) VALUES (%s, %s, %s)",
            [(file_id, b, h) for b, admins in codes.relations.items() for h in admins],
        )
    stat_rows = compute_stats(conn, file_id, parsed.period, now)
    DataSourceRepository(conn).mark_collected(SOURCE_ID, parsed.period[1])
    return {"file_id": file_id, "inserted_rows": len(values), "linked": reasons["linked"], "unresolved": len(values) - reasons["linked"],
            **{f"link_{k}": v for k, v in methods.items() if k}, **{f"unresolved_{k}": v for k, v in reasons.items() if k != "linked"},
            "stat_rows": stat_rows}


def collect(conn: psycopg.Connection, csv_path: Path, jscode_zip: Path, address_zip: Path | None, *, trigger: str = "manual",
            now: datetime | None = None) -> CsvResult:
    if not conn.autocommit:
        raise ValueError("autocommit 연결에서 실행해야 합니다.")
    now = now or datetime.now(KST)
    districts = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
    codes = load_codes(jscode_zip)
    addresses = load_addresses(address_zip, codes) if address_zip else None
    parsed = parse_csv(csv_path, districts, codes)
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
        stats = dict(parsed.stats) | ({f"address_{k}": v for k, v in addresses.stats.items()} if addresses else {})
        try:
            with conn.transaction():
                loaded = load(conn, parsed, codes, addresses, job_id, now)
                job = jobs.mark_succeeded(job_id, loaded["inserted_rows"], parsed.period[1], stats | loaded)
        except BaseException as exc:
            code = exc.code if isinstance(exc, CollectError) else "DB_ERROR" if isinstance(exc, psycopg.Error) else "INTERNAL_ERROR"
            try:
                jobs.mark_failed(job_id, code, True, stats | (exc.stats if isinstance(exc, CollectError) else {}))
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
    return CsvResult(job, parsed, stats | loaded)


# ── 동네 추천 연동용 조회(school-map MappedRentProvider·향후 AdminRentProvider) ──
def admin_stats(conn: psycopg.Connection, admin_code: str, housing_type: str) -> dict | None:
    """활성 스냅숏의 행정동 통계(전체 계약·전체 면적). 표본·기간·완전성(확정 못 한 가능 거래 수)·출처를 함께 준다. 없으면 None."""
    row = conn.execute(
        """SELECT s.*, f.file_name, f.period_start, f.period_end FROM apt_rent_csv_stats s JOIN apt_rent_csv_files f ON f.id = s.file_id
           WHERE f.status = 'active' AND s.scope = 'admin_dong' AND s.area_key = %s AND s.housing_type = %s
             AND s.contract_scope = 'all' AND s.area_band = 'all'""",
        (admin_code, housing_type),
    ).fetchone()
    if row is None:
        return None
    return {
        "admin_dong_code": admin_code, "housing_type": housing_type, "samples": row["sample_count"], "sample_level": row["sample_level"],
        "avg_deposit": row["deposit_avg"], "avg_monthly": row["monthly_avg"], "median_deposit": row["deposit_median"],
        "median_monthly": row["monthly_median"], "period": f"{row['period_start']:%Y-%m}~{row['period_end']:%Y-%m}",
        "possible_unlinked": row["possible_unlinked"], "complete": row["possible_unlinked"] == 0,
        "source_id": SOURCE_ID, "source_file": row["file_name"], "min_samples": MIN_SAMPLE,
    }
