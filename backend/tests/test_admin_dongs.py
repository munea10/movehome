"""부산 행정동·관할 법정동·대표 좌표(collectors/admin_dongs.py)와 추천 연동 정책 집중 테스트.

- 합성: 행정안전부 고정폭 파일(CP949)·SGIS 셰이프파일(shp·shx·dbf)을 바이트로 만들어 시험한다(행정동 이름·좌표는 가짜).
- 실제: data/raw/admin_dongs/에 B가 받은 원천이 있으면 불변식(개수는 원천에서 직접 세어 비교)만 확인하고, 없으면 건너뛴다.
"""
import io
import math
import struct
import zipfile
from datetime import date
from pathlib import Path

import psycopg
import pytest

from app import neighborhoods as nb
from app.collectors import CollectError
from app.collectors import admin_dongs as ad

RAW = Path(__file__).resolve().parents[2] / "data" / "raw" / "admin_dongs"
REAL_JS = RAW / "jscode20261111.zip"
REAL_SGIS = RAW / "국가데이터처_SGIS 행정구역 통계 및 경계_20250630.zip"
DISTRICTS = {"중구": "26110", "서구": "26140", "해운대구": "26350"}


# ── 합성 원천 만들기 ──
H_HEADER = [("행정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("생성일자", 8), ("말소일자", 8)]
B_HEADER = [("법정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("동리명", 30), ("생성일자", 8), ("말소일자", 8)]
M_HEADER = [("행정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("법정동코드", 10), ("동리명", 30), ("생성일자", 8), ("말소일자", 8)]


def fixed(header, rows) -> bytes:
    """머리글 열 시작 위치에 값을 맞춘 CP949 고정폭 파일(실제 원천과 같은 방식)."""
    def line(values):
        out = b""
        for (_, width), value in zip(header, values):
            out += value.encode("cp949").ljust(width + 1, b" ")
        return out
    return b"\n".join([line([h for h, _ in header])] + [line(r) for r in rows]) + b"\n"


def jscode(h_rows, b_rows, mix_rows) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("KIKcd_H.20261111", fixed(H_HEADER, h_rows))
        z.writestr("KIKcd_B.20261111", fixed(B_HEADER, b_rows))
        z.writestr("KIKmix.20261111", fixed(M_HEADER, mix_rows))
    return buf.getvalue()


def h(code, gu, dong, ended=""):
    return [code, "부산광역시", gu, dong, "19950101", ended]


def b(code, gu, dong, ri=""):
    return [code, "부산광역시", gu, dong, ri, "19950101", ""]


def m(hcode, gu, hname, bcode, bname, ended=""):
    return [hcode, "부산광역시", gu, hname, bcode, bname, "19950101", ended]


def basic_codes():
    h_rows = [h("2600000000", "", ""), h("2611000000", "중구", ""), h("2611051000", "중구", "영주제1동"), h("2611052000", "중구", "중앙동"),
              h("2614051000", "서구", "동대신제1동"), h("2614099000", "서구", "폐지동", ended="20200101"),
              h("2635051000", "해운대구", "우제1동"), h("2635052000", "해운대구", "우제2동")]
    b_rows = [b("2611010100", "중구", "영주동"), b("2611010200", "중구", "중앙동1가"), b("2611010300", "중구", "중앙동2가"),
              b("2614010100", "서구", "동대신동1가"), b("2635010500", "해운대구", "우동")]
    mix = [m("2611000000", "중구", "", "2611000000", "중구"),  # 시·구 단위 행(행정동 아님)
           m("2611051000", "중구", "영주제1동", "2611010100", "영주동"), m("2611052000", "중구", "중앙동", "2611010200", "중앙동1가"),
           m("2611052000", "중구", "중앙동", "2611010300", "중앙동2가"), m("2614051000", "서구", "동대신제1동", "2614010100", "동대신동1가"),
           m("2635051000", "해운대구", "우제1동", "2635010500", "우동"), m("2635052000", "해운대구", "우제2동", "2635010500", "우동"),
           m("2611051000", "중구", "영주제1동", "2611010200", "중앙동1가", ended="20190101")]
    return h_rows, b_rows, mix


def square(lat, lng, half_m=400, hole=False):
    """UTM-K 시계 방향 정사각형(바깥 고리). hole이면 반시계 작은 사각형."""
    x, y = ad.wgs84_to_utmk(lat, lng)
    r = half_m
    ring = [(x - r, y - r), (x - r, y + r), (x + r, y + r), (x + r, y - r)]
    return list(reversed(ring)) if hole else ring


def u_shape(lat, lng):
    """면적 중심이 바깥에 있는 U자 모양(시계 방향)."""
    x, y = ad.wgs84_to_utmk(lat, lng)
    pts = [(0, 0), (0, 900), (300, 900), (300, 300), (600, 300), (600, 900), (900, 900), (900, 0)]
    return [(x + px, y + py) for px, py in pts]


def dbf(fields, records) -> bytes:
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(w for _, w in fields)
    out = struct.pack("<BBBBIHH20x", 3, 125, 6, 30, len(records), header_len, record_len)
    for name, width in fields:
        out += name.encode().ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([width, 0]) + b"\0" * 14
    out += b"\r"
    for rec in records:
        out += b" " + b"".join(v.encode("utf-8").ljust(w, b" ")[:w] for v, (_, w) in zip(rec, fields))
    return out + b"\x1a"


def shapefile(polys: list[list[list[tuple[float, float]]]]) -> tuple[bytes, bytes]:
    records, index, offset = b"", b"", 50
    for n, rings in enumerate(polys, 1):
        pts = [p for ring in rings for p in ring]
        parts, k = [], 0
        for ring in rings:
            parts.append(k)
            k += len(ring)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        content = struct.pack("<i4d2i", 5, min(xs), min(ys), max(xs), max(ys), len(rings), len(pts))
        content += struct.pack(f"<{len(parts)}i", *parts) + b"".join(struct.pack("<2d", *p) for p in pts)
        records += struct.pack(">2i", n, len(content) // 2) + content
        index += struct.pack(">2i", offset, len(content) // 2)
        offset += 4 + len(content) // 2

    def header(length_words):
        return struct.pack(">7i", 9994, 0, 0, 0, 0, 0, length_words) + struct.pack("<2i8d", 1000, 5, 0, 0, 0, 0, 0, 0, 0, 0)
    return header(50 + len(records) // 2) + records, header(50 + len(index) // 2) + index


PRJ = ('PROJCS["Korea_2000_Korea_Unified_Coordinate_System",GEOGCS["GCS_Korea_2000",DATUM["D_Korea_2000",SPHEROID["GRS_1980",'
       '6378137.0,298.257222101]]],PROJECTION["Transverse_Mercator"],PARAMETER["Central_Meridian",127.5]]')


def sgis_zip(path: Path, dongs: list[tuple[str, str, list]], sigungu=(("21010", "중구"), ("21020", "서구"), ("21090", "해운대구"))) -> Path:
    shp, shx = shapefile([rings for _, _, rings in dongs])
    with zipfile.ZipFile(path, "w") as z:
        base = "경계/3. 행정동 경계/bnd_dong_00_2025_2Q"
        z.writestr(f"{base}.shp", shp)
        z.writestr(f"{base}.shx", shx)
        z.writestr(f"{base}.prj", PRJ)
        z.writestr(f"{base}.dbf", dbf([("BASE_DATE", 8), ("ADM_CD", 8), ("ADM_NM", 25)], [("20250630", c, n) for c, n, _ in dongs]))
        z.writestr("경계/2. 시군구 경계/bnd_sigungu_00_2025_2Q.dbf", dbf([("BASE_DATE", 8), ("SIGUNGU_CD", 5), ("SIGUNGU_NM", 20)],
                                                                        [("20250630", c, n) for c, n in sigungu]))
    return path


def basic_sgis(tmp_path, extra=()):
    return sgis_zip(tmp_path / "sgis.zip", [
        ("21010510", "영주1동", [square(35.11, 129.03)]), ("21010520", "중앙동", [u_shape(35.10, 129.04)]),
        ("21020510", "동대신1동", [square(35.11, 129.02, 500), square(35.11, 129.02, 300, hole=True)]),  # 중심이 구멍 안
        ("21090510", "우1동", [square(35.16, 129.16, 200), square(35.17, 129.15, 600)]),  # 두 조각: 큰 조각에 대표점
        ("21090520", "우2동", [square(35.165, 129.17)]), *extra,
    ])


# ── 고정폭 파일·코드 ──
def test_parse_jscode_active_busan_dongs_and_relations():
    codes = ad.parse_jscode(jscode(*basic_codes()), DISTRICTS)
    assert [d.code for d in codes.dongs] == ["2611051000", "2611052000", "2614051000", "2635051000", "2635052000"]  # 시·구 행·말소 제외
    assert codes.dongs[0].name == "영주제1동" and codes.dongs[0].district_code == "26110" and codes.dongs[0].created_on == date(1995, 1, 1)
    assert len(codes.links) == 6  # 말소된 관계·시·구 단위 행 제외
    assert dict(codes.relation) == {"1:1": 2, "1:N": 2, "N:1": 2}  # 영주·동대신 1:1, 중앙동 1:N, 우동 N:1
    assert codes.stats["legal_dongs_shared"] == 1 and codes.stats["admin_without_link"] == 0
    assert {l.legal_name for l in codes.links if l.admin_code == "2611052000"} == {"중앙동1가", "중앙동2가"}


@pytest.mark.parametrize("mutate, code", [
    (lambda h, b, m: m.append(m_row := ["2611051000", "부산광역시", "중구", "영주제1동", "2614010100", "동대신동1가", "19950101", ""]), "SOURCE_BAD_RESPONSE"),  # 다른 구·군 법정동
    (lambda h, b, m: h.append(["2611059000", "부산광역시", "중구", "영주제1동", "19950101", ""]), "SOURCE_BAD_RESPONSE"),  # 같은 구 같은 이름
    (lambda h, b, m: h.append(["2699051000", "부산광역시", "없는구", "합성동", "19950101", ""]), "SOURCE_BAD_RESPONSE"),
])
def test_parse_jscode_rejects_inconsistent_source(mutate, code):
    rows = basic_codes()
    mutate(*rows)
    with pytest.raises(CollectError) as err:
        ad.parse_jscode(jscode(*rows), DISTRICTS)
    assert err.value.code == code


def test_parse_jscode_requires_all_three_files():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("KIKcd_H.20261111", fixed(H_HEADER, []))
    with pytest.raises(CollectError) as err:
        ad.parse_jscode(buf.getvalue(), DISTRICTS)
    assert err.value.code == "SOURCE_FORMAT"


def test_admin_name_keys_only_drop_je_before_number():
    assert ad.admin_name_keys("영주제1동") == {"영주제1동", "영주1동"}
    assert ad.admin_name_keys("거제제1동") == {"거제제1동", "거제1동"}  # '거제'의 제는 이름의 일부
    assert ad.admin_name_keys("중앙동") == {"중앙동"} and ad.admin_name_keys("기장읍") == {"기장읍"}


# ── 좌표 ──
def test_utmk_transform_origin_and_round_trip():
    assert ad.wgs84_to_utmk(38.0, 127.5) == pytest.approx((1_000_000, 2_000_000), abs=1e-6)
    for lat, lng in ((35.1798, 129.0750), (35.0, 128.8), (35.4, 129.3)):
        assert ad.utmk_to_wgs84(*ad.wgs84_to_utmk(lat, lng)) == pytest.approx((lat, lng), abs=1e-8)


def test_interior_point_concave_hole_and_multipart():
    u = [u_shape(35.10, 129.04)]
    assert ad._inside(ad.interior_point(u), u)  # 면적 중심이 바깥인 U자
    holed = [square(35.11, 129.02, 500), square(35.11, 129.02, 300, hole=True)]
    point = ad.interior_point(holed)
    assert ad._inside(point, holed) and not ad._inside(point, [holed[1]])  # 구멍 안이 아님
    multi = [square(35.16, 129.16, 200), square(35.17, 129.15, 600)]
    lat, lng = ad.utmk_to_wgs84(*ad.interior_point(multi))
    assert abs(lat - 35.17) < 0.01 and abs(lng - 129.15) < 0.01  # 큰 조각


def test_locate_one_to_one_and_unmatched(tmp_path):
    codes = ad.parse_jscode(jscode(*basic_codes()), DISTRICTS)
    bounds = ad.parse_sgis(basic_sgis(tmp_path, extra=[("21020999", "없는동", [square(35.12, 129.01)])]))
    located = ad.locate(codes, bounds)
    assert set(located.points) == {d.code for d in codes.dongs} and located.unmatched_admin == []
    assert located.unmatched_sgis == [("21020999", "서구", "없는동")]
    for code, (lat, lng, sgis) in located.points.items():
        assert ad._inside(ad.wgs84_to_utmk(lat, lng), bounds.polygons[sgis])
    assert bounds.base_date == date(2025, 6, 30)


def test_locate_refuses_ambiguous_claims(tmp_path):
    h_rows, b_rows, mix = basic_codes()
    h_rows.append(h("2611053000", "중구", "영주1동"))  # '영주제1동'과 '영주1동'이 같은 SGIS 경계를 함께 가리킨다
    mix.append(m("2611053000", "중구", "영주1동", "2611010100", "영주동"))
    codes = ad.parse_jscode(jscode(h_rows, b_rows, mix), DISTRICTS)
    located = ad.locate(codes, ad.parse_sgis(basic_sgis(tmp_path)))
    assert {d.code for d in located.unmatched_admin} == {"2611051000", "2611053000"} and "2611051000" not in located.points


def test_parse_sgis_rejects_unexpected_projection(tmp_path):
    path = basic_sgis(tmp_path)
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        for n, data in files.items():
            z.writestr(n, b'GEOGCS["WGS84"]' if n.endswith(".prj") else data)
    with pytest.raises(CollectError) as err:
        ad.parse_sgis(bad)
    assert err.value.code == "SOURCE_FORMAT"


# ── 적재(테스트 DB 임시 스키마) ──
def write_js(tmp_path, rows, name="jscode20261111.zip") -> Path:
    path = tmp_path / name
    path.write_bytes(jscode(*rows))
    return path


def snapshot(conn):
    return (conn.execute("SELECT * FROM admin_dongs ORDER BY code").fetchall(),
            conn.execute("SELECT admin_code, legal_code, ended_at FROM admin_dong_legal_dongs ORDER BY 1, 2").fetchall())


def test_collect_loads_codes_links_coordinates_and_is_idempotent(db_conn, tmp_path):
    result = ad.collect(db_conn, write_js(tmp_path, basic_codes()), basic_sgis(tmp_path))
    assert result.stats["inserted"] == 5 and result.stats["located"] == 5 and result.stats["links"] == 6
    row = db_conn.execute("SELECT * FROM admin_dongs WHERE code = '2611051000'").fetchone()
    assert (row["sgis_code"], row["location_source_id"], row["location_base_date"], row["code_base_date"], row["location_method"]) == (
        "21010510", "ADM-02", date(2025, 6, 30), date(2026, 11, 11), "sgis_boundary_interior_point")
    assert row["lat"] == pytest.approx(35.11, abs=0.005)
    before = snapshot(db_conn)
    ad.collect(db_conn, write_js(tmp_path, basic_codes()), basic_sgis(tmp_path))
    after = snapshot(db_conn)
    assert [{k: v for k, v in r.items() if k != "collected_at"} for r in after[0]] == [{k: v for k, v in r.items() if k != "collected_at"} for r in before[0]]
    assert after[1] == before[1]
    sources = {r["id"]: r for r in db_conn.execute("SELECT id, base_date, collected_at FROM data_sources WHERE id LIKE 'ADM-%'").fetchall()}
    assert sources["ADM-01"]["base_date"] == date(2026, 11, 11) and sources["ADM-02"]["base_date"] == date(2025, 6, 30)


def test_without_boundaries_codes_load_but_no_coordinates(db_conn, tmp_path):
    result = ad.collect(db_conn, write_js(tmp_path, basic_codes()), None)
    assert result.stats["located"] == 0
    assert db_conn.execute("SELECT count(*) AS n, count(lat) AS l FROM admin_dongs").fetchone() == {"n": 5, "l": 0}
    with pytest.raises(nb.Missing):
        nb.DbDongProvider(db_conn).dongs()  # 좌표 없는 행정동으로는 추천하지 않는다(구·군청 좌표로 대체하지 않음)


def test_missing_existing_dong_rejects_everything(db_conn, tmp_path):
    ad.collect(db_conn, write_js(tmp_path, basic_codes()), basic_sgis(tmp_path))
    before = snapshot(db_conn)
    h_rows, b_rows, mix = basic_codes()
    h_rows = [r for r in h_rows if r[0] != "2635052000"]
    mix = [r for r in mix if r[0] != "2635052000"]
    with pytest.raises(CollectError) as err:
        ad.collect(db_conn, write_js(tmp_path, (h_rows, b_rows, mix), "jscode20261201.zip"), basic_sgis(tmp_path))
    assert err.value.code == "SOURCE_MISSING_EXISTING" and snapshot(db_conn) == before


def test_removed_link_is_ended_not_deleted(db_conn, tmp_path):
    ad.collect(db_conn, write_js(tmp_path, basic_codes()), basic_sgis(tmp_path))
    h_rows, b_rows, mix = basic_codes()
    mix = [r for r in mix if not (r[0] == "2611052000" and r[4] == "2611010300")]
    result = ad.collect(db_conn, write_js(tmp_path, (h_rows, b_rows, mix), "jscode20261201.zip"), basic_sgis(tmp_path))
    assert result.stats["links_ended"] == 1
    row = db_conn.execute("SELECT ended_at FROM admin_dong_legal_dongs WHERE admin_code = '2611052000' AND legal_code = '2611010300'").fetchone()
    assert row["ended_at"] is not None


def test_migration_0012_constraints(db_conn):
    with pytest.raises(psycopg.errors.CheckViolation):  # 출처 없는 좌표는 저장할 수 없다
        db_conn.execute("INSERT INTO admin_dongs (code, district_code, name, lat, lng, source_id) VALUES ('2611051000', '26110', '합성동', 35.1, 129.0, 'ADM-01')")


# ── 전월세 중복 집계 방지·추천 연동 ──
def test_exclusive_rent_mapping_never_counts_shared_legal_dong_twice(db_conn, tmp_path):
    ad.collect(db_conn, write_js(tmp_path, basic_codes()), basic_sgis(tmp_path))
    mapping, excluded = nb.exclusive_rent_mapping(db_conn)
    assert excluded == 1  # 우동은 우제1동·우제2동에 걸쳐 어느 쪽에도 넣지 않는다
    assert "2635051000" not in mapping and "2635052000" not in mapping
    assert sorted(mapping["2611052000"]) == [("26110", "중앙동1가"), ("26110", "중앙동2가")]
    stats = {("26110", "중앙동1가"): (1000, 50, 4, "p"), ("26110", "중앙동2가"): (2000, 80, 6, "p"), ("26350", "우동"): (9000, 99, 50, "p")}
    provider = nb.MappedRentProvider(mapping, lambda dc, name, hsg: stats.get((dc, name)))
    dongs = nb.DbDongProvider(db_conn).dongs()
    totals = [provider.stat(d, "monthly") for d in dongs]
    assert sum(s.samples for s in totals if s) == 10  # 우동 50건은 어디에도 들어가지 않는다(중복 0)
    joint = provider.stat(next(d for d in dongs if d.code == "2611052000"), "monthly")
    assert (joint.avg_deposit, joint.avg_monthly, joint.samples) == (1600, 68, 10)


def test_min_rent_samples_matches_data02_five():
    assert nb.MIN_RENT_SAMPLES == 5
    from tests.test_neighborhoods import DONGS, FakeStations, conditions, full_rent, sources
    rent = full_rent([(800, 50, 4), (800, 50, 5), (800, 50, 5), (800, 50, 5), (800, 50, 5)])
    result = nb.recommend(conditions(facilities=["subway-area"]), sources(rent, FakeStations({d.code: 400 for d in DONGS})))
    assert DONGS[0].code not in {i.dong.code for i in result["items"]} and result["excludedInsufficientRent"] == 1


def test_approximate_when_facilities_searched_for_candidates_only():
    from tests.test_neighborhoods import FakeDongs, FakeFacilities, FakeRent, FakeStations, at, conditions, sources
    many = [nb.Dong(f"27{i:08d}", f"합성{i}동", "해운대구", at(north_m=1000 * i), "TEST-DONG") for i in range(nb.CANDIDATES + 2)]
    rent = FakeRent({(d.code, "monthly"): (800, 50, 10) for d in many})
    result = nb.recommend(conditions(), sources(rent, FakeStations(), FakeFacilities({"cafe": (5, 100)}), FakeDongs(many)))
    assert result["approximate"] is True and result["componentsUsed"] == ["budget", "facilities", "station"]


def test_totals_use_only_components_common_to_all_compared_dongs():
    item_a = nb.Scored(nb.Dong("2600000001", "가", "중구", nb.LatLng(35.1, 129.0), "X"), components={"budget": 0.0, "station": 1.0})
    item_b = nb.Scored(nb.Dong("2600000002", "나", "중구", nb.LatLng(35.1, 129.0), "X"), components={"station": 1.0})
    common = nb._common([item_a, item_b])
    assert common == {"station"} and nb._total(item_a, common) == nb._total(item_b, common) == 1.0


# ── 실제 원천(있을 때만) ──
real_js = pytest.mark.skipif(not REAL_JS.exists(), reason="실제 행정동 코드 파일 없음")
real_sgis = pytest.mark.skipif(not REAL_SGIS.exists(), reason="실제 SGIS 경계 파일 없음")
BUSAN_DISTRICTS = {"중구": "26110", "서구": "26140", "동구": "26170", "영도구": "26200", "부산진구": "26230", "동래구": "26260", "남구": "26290",
                   "북구": "26320", "해운대구": "26350", "사하구": "26380", "금정구": "26410", "강서구": "26440", "연제구": "26470",
                   "수영구": "26500", "사상구": "26530", "기장군": "26710"}


@real_js
def test_real_jscode_counts_match_raw_and_cover_16_districts():
    raw = REAL_JS.read_bytes()
    codes = ad.parse_jscode(raw, BUSAN_DISTRICTS)
    h_rows = ad.parse_fixed(zipfile.ZipFile(io.BytesIO(raw)).read("KIKcd_H.20261111"))
    expected = [r for r in h_rows if r["행정동코드"].startswith("26") and not r["말소일자"] and r["행정동코드"][5:] != "00000"]
    assert len(codes.dongs) == len(expected) > 0  # 개수는 원천에서 직접 센 값과 비교(고정값 없음)
    assert {d.district_code for d in codes.dongs} == set(BUSAN_DISTRICTS.values())
    assert codes.stats["admin_without_link"] == 0 and sum(codes.relation.values()) == len(codes.links)
    assert all(l.legal_code[:5] == l.admin_code[:5] for l in codes.links)


@real_js
@real_sgis
def test_real_boundaries_link_one_to_one_and_points_inside():
    codes = ad.parse_jscode(REAL_JS.read_bytes(), BUSAN_DISTRICTS)
    bounds = ad.parse_sgis(REAL_SGIS)
    located = ad.locate(codes, bounds)
    assert len(located.points) + len(located.unmatched_admin) == len(codes.dongs)
    assert len({p[2] for p in located.points.values()}) == len(located.points)  # SGIS 경계 하나에 행정동 하나
    for lat, lng, sgis in located.points.values():
        assert ad._inside(ad.wgs84_to_utmk(lat, lng), bounds.polygons[sgis]) and 34.8 <= lat <= 35.5 and 128.7 <= lng <= 129.4
