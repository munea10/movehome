"""부산 행정동 목록·관할 법정동·대표 좌표(COMP-11, FR-007 추천 단위).

원천(B가 내려받은 공식 파일, 2026-11-28 확인)
- 행정안전부 「행정기관(행정동) 및 관할구역(법정동) 코드」 jscode20261111.zip: KIKcd_H(행정동)·KIKcd_B(법정동)·KIKmix(행정동↔관할 법정동).
  CP949 고정폭 문자 파일. 열: 코드·시도명·시군구명·읍면동명(·동리명)·생성일자·말소일자. 말소일자가 비어 있는 행만 현재 유효.
  행정동 코드(=주민등록 행정기관 코드)와 법정동 코드는 같은 10자리 형식이지만 다른 체계다(같은 숫자라도 섞지 않는다).
- 국가데이터처 SGIS 「행정구역 통계 및 경계」 2025년 2분기 행정동 경계(bnd_dong_00_2025_2Q): UTM-K(GRS80 TM, 중앙경선 127.5°,
  원점 위도 38°, 축척 0.9996, 가산 1,000,000/2,000,000 m) 다각형, 8자리 통계용 행정동 코드(부산 '21'). 행정안전부 코드와 공식 연계표가
  자료에 없으므로 같은 시군구(SGIS 시군구 경계의 이름)·같은 행정동 이름이 정확히 1:1로 맞을 때만 연결한다(이름만 비슷하면 연결하지 않음).
- 대표 좌표: 연결된 SGIS 경계 중 가장 넓은 조각의 면적 중심이 경계 안이면 그 점, 아니면 그 높이의 가로선이 경계 안을 지나는 가장 긴 구간의
  가운데. 모든 조각·구멍을 고려해 경계 안인지 확인한 점만 쓴다. 구·군청 좌표·임의 좌표로 대체하지 않는다.
- 반영: 한 트랜잭션. 행을 지우지 않는다. 저장된 행정동이 새 원천에 없으면 전체 거부(SOURCE_MISSING_EXISTING).
"""
import hashlib
import io
import logging
import math
import re
import struct
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import psycopg

from app.repositories import CollectionJobRepository, DataSourceRepository, JobConflict

from . import CollectError

logger = logging.getLogger("movehome.collector")

CODE_SOURCE, BOUNDARY_SOURCE = "ADM-01", "ADM-02"
BUSAN_PREFIX = "26"  # 행정안전부 코드
SGIS_BUSAN_PREFIX = "21"  # SGIS 통계용 코드
_LOCK_ID = 7_201_407


# ── 행정안전부 고정폭 파일 ──
def _columns(header: bytes) -> list[tuple[str, int, int]]:
    """머리글의 열 이름 시작 위치(바이트)로 열 범위를 정한다(값이 머리글 열 시작에 맞춰 있다)."""
    starts, pos = [], 0
    for token in header.split(b" "):
        if token:
            starts.append((token.decode("cp949"), pos))
        pos += len(token) + 1
    return [(name, start, starts[i + 1][1] if i + 1 < len(starts) else 10_000) for i, (name, start) in enumerate(starts)]


def parse_fixed(raw: bytes) -> list[dict[str, str]]:
    lines = raw.split(b"\n")
    cols = _columns(lines[0].rstrip(b"\r"))
    names = [c[0] for c in cols]
    rows = []
    for line in lines[1:]:
        line = line.rstrip(b"\r")
        if not line.strip():
            continue
        row = {name: line[start:end].decode("cp949").strip() for name, start, end in cols}
        if len(row[names[0]]) != 10 or not row[names[0]].isdigit():
            raise CollectError("SOURCE_FORMAT", {"bad_code_line": len(rows) + 2})
        rows.append(row)
    return rows


def _ymd(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%Y%m%d").date() if text else None
    except ValueError:
        return None


@dataclass(frozen=True)
class AdminDong:
    code: str
    district_code: str  # 행정동 코드 앞 5자리(부산 구·군)
    district_name: str
    name: str
    created_on: date | None


@dataclass(frozen=True)
class LegalLink:
    admin_code: str
    legal_code: str
    legal_name: str  # 읍면동명 + 동리명(기장군은 '기장읍 동부리')
    created_on: date | None


@dataclass
class CodeSet:
    dongs: list[AdminDong]
    links: list[LegalLink]
    stats: dict[str, int]
    relation: Counter = field(default_factory=Counter)


def parse_jscode(zip_bytes: bytes, district_codes: dict[str, str]) -> CodeSet:
    """부산 16개 구·군의 현재 행정동과 관할 법정동. district_codes: 구·군 이름 → 5자리 코드(districts 표)."""
    z = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = {n.split(".")[0]: n for n in z.namelist() if not n.endswith(".xlsx")}
    if not {"KIKcd_H", "KIKcd_B", "KIKmix"} <= set(names):
        raise CollectError("SOURCE_FORMAT", {"missing_files": 3 - len({"KIKcd_H", "KIKcd_B", "KIKmix"} & set(names))})
    h_rows, b_rows, mix_rows = (parse_fixed(z.read(names[k])) for k in ("KIKcd_H", "KIKcd_B", "KIKmix"))
    by_code = {v: k for k, v in district_codes.items()}
    active = lambda r: not r["말소일자"]  # noqa: E731
    dongs: dict[str, AdminDong] = {}
    for r in h_rows:
        code = r["행정동코드"]
        if not code.startswith(BUSAN_PREFIX) or not active(r) or code[5:] == "00000":
            continue  # 시·구·군 단위 행은 행정동이 아니다
        if code[:5] not in by_code:
            raise CollectError("SOURCE_BAD_RESPONSE", {"unknown_district": 1})
        if r["시군구명"] != by_code[code[:5]] or not r["읍면동명"]:
            raise CollectError("SOURCE_BAD_RESPONSE", {"district_name_mismatch": 1})
        dongs[code] = AdminDong(code, code[:5], r["시군구명"], r["읍면동명"], _ymd(r["생성일자"]))
    legal_names = {r["법정동코드"]: " ".join(x for x in (r["읍면동명"], r["동리명"]) if x) for r in b_rows
                   if r["법정동코드"].startswith(BUSAN_PREFIX) and active(r)}
    links: dict[tuple[str, str], LegalLink] = {}
    skipped = Counter()
    for r in mix_rows:
        h, b = r["행정동코드"], r["법정동코드"]
        if not h.startswith(BUSAN_PREFIX) or not active(r):
            continue
        if h not in dongs:
            skipped["mix_non_dong_or_inactive_admin"] += 1
            continue
        if b not in legal_names or b[5:] == "00000":
            skipped["mix_inactive_or_non_dong_legal"] += 1
            continue
        if b[:5] != h[:5]:
            raise CollectError("SOURCE_BAD_RESPONSE", {"cross_district_link": 1})
        links.setdefault((h, b), LegalLink(h, b, legal_names[b], _ymd(r["생성일자"])))
    if not dongs or not links:
        raise CollectError("SOURCE_EMPTY")
    same_name = Counter((d.district_code, d.name) for d in dongs.values())
    if any(n > 1 for n in same_name.values()):
        raise CollectError("SOURCE_BAD_RESPONSE", {"duplicate_dong_name_in_district": sum(n > 1 for n in same_name.values())})
    per_admin = Counter(l.admin_code for l in links.values())
    per_legal = Counter(l.legal_code for l in links.values())
    relation = Counter()
    for l in links.values():
        many_legal, many_admin = per_admin[l.admin_code] > 1, per_legal[l.legal_code] > 1
        relation[{(False, False): "1:1", (True, False): "1:N", (False, True): "N:1", (True, True): "N:M"}[(many_legal, many_admin)]] += 1
    stats = {
        "busan_admin_dongs": len(dongs), "links": len(links), "legal_dongs_linked": len(per_legal),
        "legal_dongs_shared": sum(n > 1 for n in per_legal.values()), "admin_without_link": len(set(dongs) - set(per_admin)),
        "busan_legal_dongs_active": sum(1 for c in legal_names if c[5:] != "00000"), **skipped,
    }
    return CodeSet(sorted(dongs.values(), key=lambda d: d.code), sorted(links.values(), key=lambda l: (l.admin_code, l.legal_code)), stats, relation)


# ── SGIS 경계(shp·dbf) ──
def _dbf(raw: bytes) -> list[dict[str, str]]:
    n, header_len, record_len = struct.unpack("<IHH", raw[4:12])
    fields, pos = [], 1
    for i in range(32, header_len - 1, 32):
        f = raw[i:i + 32]
        fields.append((f[:11].split(b"\0")[0].decode("ascii"), pos, f[16]))
        pos += f[16]
    out = []
    for k in range(n):
        rec = raw[header_len + k * record_len: header_len + (k + 1) * record_len]
        out.append({name: rec[p:p + ln].decode("utf-8").strip() for name, p, ln in fields})
    return out


def _polygons(shp: bytes, shx: bytes, indexes: list[int]) -> dict[int, list[list[tuple[float, float]]]]:
    """레코드 번호 → 고리(ring) 목록(UTM-K 좌표). Polygon(5)만 읽는다."""
    out = {}
    for idx in indexes:
        offset = struct.unpack(">i", shx[100 + idx * 8: 104 + idx * 8])[0] * 2
        shape_type = struct.unpack("<i", shp[offset + 8: offset + 12])[0]
        if shape_type != 5:
            raise CollectError("SOURCE_FORMAT", {"non_polygon": 1})
        num_parts, num_points = struct.unpack("<ii", shp[offset + 44: offset + 52])
        parts = list(struct.unpack(f"<{num_parts}i", shp[offset + 52: offset + 52 + 4 * num_parts]))
        base = offset + 52 + 4 * num_parts
        pts = struct.unpack(f"<{2 * num_points}d", shp[base: base + 16 * num_points])
        coords = list(zip(pts[0::2], pts[1::2]))
        out[idx] = [coords[parts[i]: parts[i + 1] if i + 1 < num_parts else num_points] for i in range(num_parts)]
    return out


def _area(ring) -> float:
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1])) / 2


def _inside(point, rings) -> bool:
    """짝·홀 규칙(구멍 포함). 경계 위 점은 안으로 보지 않을 수 있다."""
    x, y = point
    hit = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                hit = not hit
    return hit


def _groups(rings) -> list[list]:
    """shapefile 규칙: 시계 방향(면적 음수)이 바깥 고리, 반시계가 구멍. 구멍을 들어 있는 바깥 고리에 붙인다."""
    outers = [[r] for r in rings if _area(r) < 0]
    for hole in (r for r in rings if _area(r) >= 0):
        for group in outers:
            if _inside(hole[0], [group[0]]):
                group.append(hole)
                break
    return outers


def interior_point(rings) -> tuple[float, float]:
    """가장 넓은 조각의 면적 중심(안이면) 또는 그 높이의 가로선이 지나는 가장 긴 내부 구간의 가운데. 경계 안인지 확인한 점만 돌려준다."""
    groups = _groups(rings) or [rings]
    main = max(groups, key=lambda g: abs(_area(g[0])) - sum(abs(_area(h)) for h in g[1:]))
    outer = main[0]
    a = _area(outer)
    cx = sum((x1 + x2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(outer, outer[1:] + outer[:1])) / (6 * a)
    cy = sum((y1 + y2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(outer, outer[1:] + outer[:1])) / (6 * a)
    if _inside((cx, cy), rings):
        return cx, cy
    ys = [y for _, y in outer]
    for frac in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8):
        y = cy if frac == 0.5 else min(ys) + (max(ys) - min(ys)) * frac
        xs = sorted((x2 - x1) * (y - y1) / (y2 - y1) + x1 for ring in main for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1])
                    if (y1 > y) != (y2 > y))
        spans = [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]
        if spans:
            left, right = max(spans, key=lambda s: s[1] - s[0])
            point = ((left + right) / 2, y)
            if _inside(point, rings):
                return point
    raise CollectError("BOUNDARY_NO_INTERIOR_POINT")


# UTM-K(GRS80 TM) → 위경도. GRS80과 WGS84 차이는 mm 수준이라 같은 값으로 본다.
_A, _F = 6378137.0, 1 / 298.257222101
_K0, _LON0, _LAT0, _FE, _FN = 0.9996, math.radians(127.5), math.radians(38.0), 1_000_000.0, 2_000_000.0


def _meridian(lat: float) -> float:
    e2 = _F * (2 - _F)
    e4, e6 = e2 * e2, e2 * e2 * e2
    return _A * ((1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * lat - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * math.sin(2 * lat)
                 + (15 * e4 / 256 + 45 * e6 / 1024) * math.sin(4 * lat) - (35 * e6 / 3072) * math.sin(6 * lat))


def utmk_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """(위도, 경도). Snyder 횡메르카토르 역변환."""
    e2 = _F * (2 - _F)
    ep2 = e2 / (1 - e2)
    m = _meridian(_LAT0) + (y - _FN) / _K0
    mu = m / (_A * (1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
            + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    c1, t1 = ep2 * math.cos(phi1) ** 2, math.tan(phi1) ** 2
    n1 = _A / math.sqrt(1 - e2 * math.sin(phi1) ** 2)
    r1 = _A * (1 - e2) / (1 - e2 * math.sin(phi1) ** 2) ** 1.5
    d = (x - _FE) / (n1 * _K0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (d ** 2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * ep2) * d ** 4 / 24
                                               + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * ep2 - 3 * c1 ** 2) * d ** 6 / 720)
    lon = _LON0 + (d - (1 + 2 * t1 + c1) * d ** 3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * ep2 + 24 * t1 ** 2) * d ** 5 / 120) / math.cos(phi1)
    return math.degrees(lat), math.degrees(lon)


def wgs84_to_utmk(lat: float, lon: float) -> tuple[float, float]:
    """(x, y). 검증용 정변환(학교 좌표를 경계와 같은 좌표계로 옮길 때)."""
    e2 = _F * (2 - _F)
    ep2 = e2 / (1 - e2)
    phi, lam = math.radians(lat), math.radians(lon)
    n = _A / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    t, c = math.tan(phi) ** 2, ep2 * math.cos(phi) ** 2
    a = (lam - _LON0) * math.cos(phi)
    x = _FE + _K0 * n * (a + (1 - t + c) * a ** 3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * a ** 5 / 120)
    y = _FN + _K0 * (_meridian(phi) - _meridian(_LAT0) + n * math.tan(phi) * (
        a * a / 2 + (5 - t + 9 * c + 4 * c * c) * a ** 4 / 24 + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * a ** 6 / 720))
    return x, y


@dataclass
class Boundaries:
    base_date: date
    polygons: dict[str, list]  # SGIS 코드 → 고리 목록(UTM-K)
    names: dict[str, tuple[str, str]]  # SGIS 코드 → (시군구명, 행정동명)


def parse_sgis(zip_path: Path) -> Boundaries:
    with zipfile.ZipFile(zip_path) as z:
        members = {}
        for info in z.infolist():
            name = info.filename if info.flag_bits & 0x800 else info.filename.encode("cp437").decode("cp949")
            base = name.rsplit("/", 1)[-1]
            if base.startswith(("bnd_dong_00_", "bnd_sigungu_00_")) and base.endswith((".dbf", ".shp", ".shx", ".prj")):
                members[base.split("_")[1] + base[-4:]] = info
        need = {"dong.dbf", "dong.shp", "dong.shx", "dong.prj", "sigungu.dbf"}
        if not need <= set(members):
            raise CollectError("SOURCE_FORMAT", {"missing_boundary_files": len(need - set(members))})
        prj = z.read(members["dong.prj"]).decode("ascii", "replace")
        if "Transverse_Mercator" not in prj or "127.5" not in prj or "GRS_1980" not in prj:
            raise CollectError("SOURCE_FORMAT", {"unexpected_projection": 1})
        dong_rows = _dbf(z.read(members["dong.dbf"]))
        sigungu = {r["SIGUNGU_CD"]: r["SIGUNGU_NM"] for r in _dbf(z.read(members["sigungu.dbf"]))}
        busan = [(i, r) for i, r in enumerate(dong_rows) if r["ADM_CD"].startswith(SGIS_BUSAN_PREFIX)]
        shp, shx = z.read(members["dong.shp"]), z.read(members["dong.shx"])
    dates = {r["BASE_DATE"] for _, r in busan}
    if len(dates) != 1 or not busan:
        raise CollectError("SOURCE_FORMAT", {"base_dates": len(dates)})
    polys = _polygons(shp, shx, [i for i, _ in busan])
    return Boundaries(
        _ymd(dates.pop()), {r["ADM_CD"]: polys[i] for i, r in busan},
        {r["ADM_CD"]: (sigungu.get(r["ADM_CD"][:5], ""), r["ADM_NM"]) for _, r in busan},
    )


@dataclass
class Located:
    points: dict[str, tuple[float, float, str]]  # 행정안전부 행정동 코드 → (위도, 경도, SGIS 코드)
    unmatched_admin: list[AdminDong]
    unmatched_sgis: list[tuple[str, str, str]]


def admin_name_keys(name: str) -> set[str]:
    """행정안전부 이름의 비교 후보: 원래 이름과, 숫자 바로 앞 '제' 하나만 뺀 이름('영주제1동' → '영주1동', '거제제1동' → '거제1동').
    SGIS는 '제' 없이 적는다(실제 원천 2026-11-28 확인). SGIS 이름은 바꾸지 않는다(거제1동의 '제'는 이름의 일부)."""
    return {name, re.sub(r"제(?=\d+동$)", "", name, count=1)}


def locate(codes: CodeSet, bounds: Boundaries) -> Located:
    """같은 시군구·같은 이름(행정안전부 표기 차이만 허용)이 양쪽에서 1:1일 때만 연결하고 경계 안 대표점을 만든다."""
    sgis_by_key = defaultdict(list)
    for code, (gu, name) in bounds.names.items():
        sgis_by_key[(gu, name)].append(code)
    admin_by_key = defaultdict(list)
    for d in codes.dongs:
        admin_by_key[(d.district_name, d.name)].append(d)
    claims = Counter(code for admins in admin_by_key.values() for d in admins
                     for code in {c for k in admin_name_keys(d.name) for c in sgis_by_key.get((d.district_name, k), [])})
    points, unmatched_admin, used = {}, [], set()
    for (gu, name), admins in admin_by_key.items():
        sgis = sorted({c for k in admin_name_keys(name) for c in sgis_by_key.get((gu, k), [])})
        # 양쪽 모두 1:1이어야 한다: 이 행정동 후보가 하나이고, 그 SGIS 경계를 다른 행정동이 함께 가리키지 않아야 한다.
        if len(admins) != 1 or len(sgis) != 1 or claims[sgis[0]] != 1:
            unmatched_admin.extend(admins)
            continue
        x, y = interior_point(bounds.polygons[sgis[0]])
        lat, lng = utmk_to_wgs84(x, y)
        if not (34.8 <= lat <= 35.5 and 128.7 <= lng <= 129.4):
            raise CollectError("BOUNDARY_OUT_OF_BUSAN")
        points[admins[0].code] = (lat, lng, sgis[0])
        used.add(sgis[0])
    unmatched_sgis = sorted((c, *bounds.names[c]) for c in bounds.names if c not in used)
    return Located(points, sorted(unmatched_admin, key=lambda d: d.code), unmatched_sgis)


# ── 반영 ──
@dataclass(frozen=True)
class AdminResult:
    job: dict
    codes: CodeSet
    located: Located
    stats: dict[str, int]


def load(conn: psycopg.Connection, codes: CodeSet, located: Located, boundary_date: date, code_base: date) -> dict[str, int]:
    """한 트랜잭션 안에서 호출. 행을 지우지 않으며 저장된 행정동이 새 원천에 없으면 전체 거부. 좌표는 연결된 행정동만 쓰고 나머지는 NULL."""
    current = {r["code"] for r in conn.execute("SELECT code FROM admin_dongs WHERE source_id = %s", (CODE_SOURCE,)).fetchall()}
    missing = current - {d.code for d in codes.dongs}
    if missing:
        raise CollectError("SOURCE_MISSING_EXISTING", {"missing_existing": len(missing)})
    counts = Counter()
    for d in codes.dongs:
        lat, lng, sgis = located.points.get(d.code, (None, None, None))
        row = conn.execute(
            """
            INSERT INTO admin_dongs AS a (code, district_code, name, lat, lng, source_id, created_on, sgis_code, location_source_id,
                                          location_base_date, location_method, code_base_date)
            VALUES (%(code)s, %(district)s, %(name)s, %(lat)s, %(lng)s, %(src)s, %(created)s, %(sgis)s, %(loc_src)s, %(loc_date)s, %(method)s, %(base)s)
            ON CONFLICT (code) DO UPDATE SET district_code = EXCLUDED.district_code, name = EXCLUDED.name, lat = EXCLUDED.lat,
                lng = EXCLUDED.lng, created_on = EXCLUDED.created_on, sgis_code = EXCLUDED.sgis_code,
                location_source_id = EXCLUDED.location_source_id, location_base_date = EXCLUDED.location_base_date,
                location_method = EXCLUDED.location_method, code_base_date = EXCLUDED.code_base_date, collected_at = now()
            WHERE a.source_id = EXCLUDED.source_id
            RETURNING (xmax = 0) AS inserted
            """,
            {"code": d.code, "district": d.district_code, "name": d.name, "lat": lat, "lng": lng, "src": CODE_SOURCE, "created": d.created_on,
             "sgis": sgis, "loc_src": BOUNDARY_SOURCE if lat is not None else None, "loc_date": boundary_date if lat is not None else None,
             "method": "sgis_boundary_interior_point" if lat is not None else None, "base": code_base},
        ).fetchone()
        counts["conflict" if row is None else "inserted" if row["inserted"] else "updated"] += 1
    # 관할 관계는 지우지 않는다: 새 원천에 있으면 유효(ended_at NULL), 원천에서 빠진 관계는 종료 시각만 남긴다(공식 원천의 관할 변경).
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO admin_dong_legal_dongs AS l (admin_code, legal_code, legal_name, created_on, code_base_date) VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (admin_code, legal_code) DO UPDATE SET legal_name = EXCLUDED.legal_name, created_on = EXCLUDED.created_on,
                   code_base_date = EXCLUDED.code_base_date, ended_at = NULL""",
            [(l.admin_code, l.legal_code, l.legal_name, l.created_on, code_base) for l in codes.links],
        )
    counts["links_ended"] = conn.execute(
        """UPDATE admin_dong_legal_dongs SET ended_at = now() WHERE ended_at IS NULL
           AND (admin_code, legal_code) NOT IN (SELECT * FROM unnest(%s::char(10)[], %s::char(10)[]))""",
        ([l.admin_code for l in codes.links], [l.legal_code for l in codes.links]),
    ).rowcount
    DataSourceRepository(conn).mark_collected(CODE_SOURCE, code_base)
    if located.points:
        DataSourceRepository(conn).mark_collected(BOUNDARY_SOURCE, boundary_date)
    return {"inserted": counts["inserted"], "updated": counts["updated"], "conflicts": counts["conflict"],
            "located": len(located.points), "unlocated": len(codes.dongs) - len(located.points), "links": len(codes.links),
            "links_ended": counts["links_ended"]}


def code_base_date(zip_path: Path) -> date:
    """파일 이름의 기준일(jscodeYYYYMMDD.zip)."""
    stem = zip_path.stem
    found = _ymd(stem[-8:]) if stem.startswith("jscode") else None
    if found is None:
        raise CollectError("SOURCE_FORMAT", {"no_base_date_in_name": 1})
    return found


def collect(conn: psycopg.Connection, jscode_zip: Path, sgis_zip: Path | None, *, trigger: str = "manual") -> AdminResult:
    if not conn.autocommit:
        raise ValueError("autocommit 연결에서 실행해야 합니다.")
    raw = jscode_zip.read_bytes()
    base = code_base_date(jscode_zip)
    districts = {r["name"]: r["code"] for r in conn.execute("SELECT code, name FROM districts").fetchall()}
    codes = parse_jscode(raw, districts)
    codes.stats["jscode_sha256_prefix"] = int(hashlib.sha256(raw).hexdigest()[:8], 16)
    bounds = parse_sgis(sgis_zip) if sgis_zip else None
    located = locate(codes, bounds) if bounds else Located({}, list(codes.dongs), [])
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        jobs = CollectionJobRepository(conn)
        try:
            with conn.transaction():
                job_id = jobs.create("admin_dongs", trigger)["id"]
                jobs.mark_running(job_id)
        except JobConflict:
            raise CollectError("ALREADY_RUNNING") from None
        stats = dict(codes.stats) | {"unmatched_sgis": len(located.unmatched_sgis)}
        try:
            with conn.transaction():
                loaded = load(conn, codes, located, bounds.base_date if bounds else None, base)
                job = jobs.mark_succeeded(job_id, len(codes.dongs), base, stats | loaded)
        except BaseException as exc:
            code = exc.code if isinstance(exc, CollectError) else "DB_ERROR" if isinstance(exc, psycopg.Error) else "INTERNAL_ERROR"
            try:
                jobs.mark_failed(job_id, code, True, stats | (exc.stats if isinstance(exc, CollectError) else {}))
            except psycopg.Error:
                logger.error("collect_job_record_failed dataset=admin_dongs")
            if isinstance(exc, CollectError) or not isinstance(exc, Exception):
                raise
            raise CollectError(code) from None
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
        except psycopg.Error:
            logger.warning("collect_unlock_failed dataset=admin_dongs")
    return AdminResult(job, codes, located, stats | loaded)
