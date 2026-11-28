"""DATA-05 학교 좌표 연결(전국초중등학교위치표준데이터 ↔ NEIS) 집중 테스트.

- 합성 CSV·합성 학교로 파싱·연결 규칙·보존을 확인한다(테스트 DB 임시 스키마).
- data/raw/schools/에 B가 받은 실제 파일(위치 CSV, NEIS 원본 응답)이 있으면 실제 데이터 테스트도 실행하고, 없으면 건너뛴다.
"""
import csv
import hashlib
import io
import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.collectors import CollectError
from app.collectors import school_locations as sl
from app.collectors import schools as sc
from app.collectors.neis import NeisClient
from app.map_service import LatLng, straight_distance_m
from app.repositories import CollectionJobRepository, SchoolRepository
from tests.fake_neis import FakeNeis, paged, school

TODAY = date(2026, 11, 28)
NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
RAW = Path(__file__).resolve().parents[2] / "data" / "raw" / "schools"
REAL_CSV = RAW / "한국교육시설안전원_초중등학교위치.csv"
REAL_NEIS = RAW / "neis_schoolInfo_C10_20261128.json"
REAL_CSV_SHA256 = "36636f7320eea5a9dafca63da32dbc375f838ec44fc2807b6c0db4a5cb5731a0"


def loc(i: int, *, name: str | None = None, level: str = "초등학교", road: str | None = None, lat: str = "35.17", lng: str = "129.07",
        office: str = "7150000", status: str = "운영", kind: str = "공립", base: str = "2026-10-01", record: str | None = None) -> dict:
    road = road or f"부산광역시 해운대구 합성로 {i}"
    return {
        "학교ID": record or f"B{i:09d}", "학교명": name or f"합성{i}{level}", "학교급구분": level, "설립일자": "1990-03-01", "설립형태": kind,
        "본교분교구분": "본교", "운영상태": status, "소재지지번주소": "부산광역시 해운대구 합성동 1", "소재지도로명주소": road,
        "시도교육청코드": office, "시도교육청명": "부산광역시교육청" if office == "7150000" else "합성교육청", "교육지원청코드": "7211000",
        "교육지원청명": "부산광역시합성교육지원청", "생성일자": "2013-11-29", "변경일자": "2026-07-08", "위도": lat, "경도": lng,
        "데이터기준일자": base,
    }


def to_csv(rows: list[dict], header=sl.HEADERS) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(h, "") for h in header])
    return out.getvalue()


def parsed(rows: list[dict]) -> sl.ParsedFile:
    text = to_csv(rows)
    return sl.parse(text, hashlib.sha256(text.encode()).hexdigest())


def neis(i: int, *, name: str | None = None, level: str = "elementary", address: str | None = None, kind: str = "공립",
         founded_on: date | None = None) -> dict:
    return {"id": f"{7150000 + i}", "name": name or f"합성{i}{ {'elementary': '초등학교', 'middle': '중학교', 'high': '고등학교'}.get(level, '학교') }",
            "level": level, "address": address or f"부산광역시 해운대구 합성로 {i}", "establishment_type": kind, "founded_on": founded_on}


# ── 주소 정규화 ──
@pytest.mark.parametrize("address, key", [
    ("부산광역시 사하구 감천로43번길 45", ("사하구", "감천로43번길", "45")),
    ("부산광역시 사하구 다대로 22번길 12", ("사하구", "다대로22번길", "12")),  # 실제 NEIS의 띄어 쓴 도로명
    ("부산광역시 중구 대영로 226번길 15호", ("중구", "대영로226번길", "15")),  # 실제 NEIS의 '호'
    ("부산광역시 기장군 기장읍 읍내로 69", ("기장군", "읍내로", "69")),
    ("부산광역시 강서구 공항로811번가길 46", ("강서구", "공항로811번가길", "46")),
    ("부산광역시 해운대구 해운대로 1164-9", ("해운대구", "해운대로", "1164-9")),
    ("부산광역시 사하구 감천로73번길 36 (감천동)", ("사하구", "감천로73번길", "36")),
    ("부산 사상구 백양대로 650 부산솔빛학교", ("사상구", "백양대로", "650")),
    ("부산광역시 부산진구 초읍천로 43번길", None),  # 건물번호 없음(실제 연학초)
    ("서울특별시 강남구 영동대로128길 59", None), ("", None),
])
def test_address_key(address, key):
    assert sl.address_key(address) == key


def test_name_key_ignores_only_spaces():
    assert sl.name_key("합성 초등 학교") == sl.name_key("합성초등학교") != sl.name_key("합성초등학교분교")


# ── CSV 파싱 ──
def test_parse_filters_busan_operating_rows():
    rows = [loc(1), loc(2, office="7010000", road="서울특별시 강남구 합성로 2"), loc(3, status="폐교"), loc(4, level="유치원"),
            loc(5, office="7010000"),  # 교육청은 다른데 소재지는 부산 → 쓰지 않음
            loc(6, lat="nan"), loc(7, lat="37.5"), loc(8, lat="129.07", lng="35.17"), loc(9, lat="", lng=""), loc(10, base="2026-13-01")]
    got = parsed(rows)
    assert [r.record_id for r in got.rows] == ["B000000001"]
    assert got.stats == {"total": 10, "busan": 9, "office_address_mismatch": 1, "not_operating": 1, "unknown_level": 1,
                         "bad_coordinate": 4, "bad_base_date": 1, "usable": 1}
    row = got.rows[0]
    assert (row.level, row.lat, row.lng, row.base_date) == ("elementary", 35.17, 129.07, date(2026, 10, 1))


@pytest.mark.parametrize("text, code", [
    ("", "SOURCE_EMPTY"),
    (to_csv([loc(1)], header=sl.HEADERS[:-1]), "SOURCE_FORMAT"),  # 열 누락
    (to_csv([loc(1)], header=(*sl.HEADERS[:3], "학교 급", *sl.HEADERS[4:])), "SOURCE_FORMAT"),  # 헤더 이름 변경
    (to_csv([loc(1)]) + "B9,짧은행\r\n", "SOURCE_FORMAT"),  # 열 수가 다른 행
    (to_csv([loc(1), loc(1)]), "SOURCE_PARTIAL"),  # 학교ID 중복
    (to_csv([loc(1, status="폐교")]), "SOURCE_EMPTY"),  # 쓸 수 있는 행 없음
])
def test_parse_rejects_bad_files(text, code):
    with pytest.raises(CollectError) as err:
        sl.parse(text, "0" * 64)
    assert err.value.code == code


def test_read_text_accepts_utf8_bom_and_cp949(tmp_path):
    text = to_csv([loc(1)])
    for encoding in ("utf-8-sig", "cp949"):
        path = tmp_path / f"{encoding}.csv"
        path.write_bytes(text.encode(encoding))
        decoded, digest = sl.read_text(path)
        assert sl.parse(decoded, digest).rows[0].name == "합성1초등학교"
        assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"\xff\xfe\x00\x81\xff")
    with pytest.raises(CollectError):
        sl.read_text(bad)


# ── 연결 규칙 ──
def test_link_requires_name_level_district_and_road_address():
    result = sl.match([neis(1)], parsed([loc(1)]).rows, TODAY)
    assert [(l.school_id, l.row.record_id) for l in result.links] == [("7150001", "B000000001")] and result.unlinked == {}


@pytest.mark.parametrize("school, rows, reason", [
    (neis(1, address="부산광역시 해운대구 합성로 99"), [loc(1)], "address_mismatch"),  # 같은 구·군, 건물번호 다름(이전 가능성)
    (neis(1, address="부산광역시 사하구 합성로 1"), [loc(1)], "district_mismatch"),  # 이름만 같고 다른 구·군
    (neis(1, level="middle", name="합성1초등학교"), [loc(1)], "not_in_location_data"),  # 이름 같아도 학교급 다름
    (neis(1, name="합성개명초등학교"), [loc(1)], "name_mismatch_same_address"),  # 주소만 같음(교명 변경?) → 연결 안 함
    (neis(1, kind="사립"), [loc(1)], "establishment_mismatch"),
    (neis(1), [loc(1), loc(2, name="합성1초등학교", road="부산광역시 해운대구 합성로 1")], "ambiguous_candidates"),
    (neis(1, level="special", name="합성학교"), [loc(1)], "level_not_in_location_data"),
    (neis(1, name="합성신설초등학교", founded_on=date(2027, 3, 1)), [loc(1)], "not_opened_yet"),
    (neis(1, address="부산광역시 해운대구 합성로"), [loc(1)], "address_unreadable"),
    (neis(1), [loc(2)], "not_in_location_data"),
])
def test_unlinked_reasons(school, rows, reason):
    result = sl.match([school], parsed(rows).rows, TODAY)
    assert result.links == [] and result.unlinked == {school["id"]: reason}


def test_same_name_schools_are_linked_only_by_their_own_address():
    # 실제 부산에 송정초등학교가 해운대구·강서구에 하나씩 있다.
    schools = [neis(1, name="합성송정초등학교", address="부산광역시 해운대구 합성로 1"),
               neis(2, name="합성송정초등학교", address="부산광역시 강서구 합성로 2")]
    rows = [loc(1, name="합성송정초등학교", road="부산광역시 해운대구 합성로 1", lat="35.18"),
            loc(2, name="합성송정초등학교", road="부산광역시 강서구 합성로 2", lat="35.10")]
    result = sl.match(schools, parsed(rows).rows, TODAY)
    assert sorted((l.school_id, l.row.lat) for l in result.links) == [("7150001", 35.18), ("7150002", 35.10)]


def test_one_location_row_for_two_schools_is_conflict():
    schools = [neis(1), dict(neis(1), id="7159999")]  # 같은 이름·주소의 NEIS 학교 둘
    result = sl.match(schools, parsed([loc(1)]).rows, TODAY)
    assert result.links == [] and set(result.unlinked.values()) == {"location_conflict"}


def test_campus_sharing_schools_link_to_distinct_rows():
    # 실제 자료: 중·고 병설은 같은 주소·같은 좌표지만 학교ID가 다르다.
    schools = [neis(1, name="합성중학교", level="middle", address="부산광역시 해운대구 합성로 7"),
               neis(2, name="합성고등학교", level="high", address="부산광역시 해운대구 합성로 7")]
    rows = [loc(1, name="합성중학교", level="중학교", road="부산광역시 해운대구 합성로 7"),
            loc(2, name="합성고등학교", level="고등학교", road="부산광역시 해운대구 합성로 7")]
    assert len(sl.match(schools, parsed(rows).rows, TODAY).links) == 2


# ── 반영·보존(테스트 DB 임시 스키마) ──
def _schools(conn, data):
    return sc.collect(conn, FakeNeis(paged(data, 100)), now=NOW)


def _csv_file(tmp_path, rows, name="loc.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(to_csv(rows).encode("utf-8-sig"))
    return path


def _coords(conn) -> list[tuple]:
    return [tuple(r.values()) for r in conn.execute(
        "SELECT id, lat, lng, location_record_id, location_base_date, location_address, location_file_sha256, location_linked_at "
        "FROM schools ORDER BY id").fetchall()]


def neis_rows(n: int) -> list[dict]:
    return [school(i) for i in range(n)]  # 합성{i}초등학교, 부산광역시 해운대구 합성로 {i}


def loc_rows(n: int, **kw) -> list[dict]:
    return [loc(i, name=f"합성{i}초등학교", **kw) for i in range(n)]


def test_link_stores_coordinates_with_separate_base_dates_and_is_idempotent(db_conn, tmp_path):
    _schools(db_conn, neis_rows(5))
    path = _csv_file(tmp_path, loc_rows(4))
    first = sl.link(db_conn, path, now=NOW)
    assert first.stats["linked_new"] == 4 and first.stats["unlinked_not_in_location_data"] == 1
    row = SchoolRepository(db_conn).get("7150000")
    assert (row["lat"], row["lng"], row["location_base_date"], row["base_date"]) == (35.17, 129.07, date(2026, 10, 1), date(2026, 10, 20))
    assert row["location_source_id"] == "DATA-05-LOC" and row["location_file_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert SchoolRepository(db_conn).get("7150004")["lat"] is None  # 미연결 학교에 좌표를 만들지 않는다
    before = _coords(db_conn)
    second = sl.link(db_conn, path, now=NOW)
    assert second.stats["linked_unchanged"] == 4 and _coords(db_conn) == before
    source = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone()
    assert source["base_date"] == date(2026, 10, 1) and source["collected_at"] is not None


def test_coordinate_change_in_new_file_updates(db_conn, tmp_path):
    _schools(db_conn, neis_rows(3))
    sl.link(db_conn, _csv_file(tmp_path, loc_rows(3)), now=NOW)
    moved = loc_rows(3)
    moved[0]["위도"] = "35.173"  # 약 333m: 기준(500m) 안의 정상 보정
    result = sl.link(db_conn, _csv_file(tmp_path, moved, "new.csv"), now=NOW)
    assert (result.stats["linked_updated"], result.stats["linked_unchanged"], result.stats["held_coordinate_jump"]) == (1, 2, 0)
    assert SchoolRepository(db_conn).get("7150000")["lat"] == 35.173


@pytest.mark.parametrize("label, mutate", [
    ("새 파일에서 학교 누락", lambda rows: rows[1:]),
    ("새 파일에서 주소 불일치", lambda rows: [dict(rows[0], 소재지도로명주소="부산광역시 해운대구 합성로 99"), *rows[1:]]),
    ("새 파일에서 운영 아님", lambda rows: [dict(rows[0], 운영상태="폐교"), *rows[1:]]),
    ("새 파일에서 좌표 오류", lambda rows: [dict(rows[0], 위도="0"), *rows[1:]]),
])
def test_losing_verified_link_rejects_everything(db_conn, tmp_path, label, mutate):
    _schools(db_conn, neis_rows(3))
    sl.link(db_conn, _csv_file(tmp_path, loc_rows(3)), now=NOW)
    before = _coords(db_conn)
    source_before = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone()
    with pytest.raises(CollectError) as err:
        sl.link(db_conn, _csv_file(tmp_path, mutate(loc_rows(3)), "new.csv"), now=NOW)
    assert err.value.code == "SOURCE_MISSING_EXISTING", label
    assert _coords(db_conn) == before
    assert db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone() == source_before
    job = CollectionJobRepository(db_conn).latest_per_dataset()[0]
    assert job["failure_code"] == "SOURCE_MISSING_EXISTING" and job["kept_existing_data"] is True


def test_bad_file_changes_nothing(db_conn, tmp_path):
    _schools(db_conn, neis_rows(2))
    sl.link(db_conn, _csv_file(tmp_path, loc_rows(2)), now=NOW)
    before = _coords(db_conn)
    bad = tmp_path / "bad.csv"
    bad.write_text("학교ID,학교명\r\nB1,합성\r\n", encoding="utf-8")
    with pytest.raises(CollectError) as err:
        sl.link(db_conn, bad, now=NOW)
    assert err.value.code == "SOURCE_FORMAT" and _coords(db_conn) == before


def test_link_requires_collected_schools(db_conn, tmp_path):
    with pytest.raises(CollectError) as err:
        sl.link(db_conn, _csv_file(tmp_path, loc_rows(2)), now=NOW)
    assert err.value.code == "SCHOOLS_NOT_COLLECTED"


def test_neis_recollection_keeps_coordinates_and_address_change_marks_stale(db_conn, tmp_path):
    _schools(db_conn, neis_rows(3))
    sl.link(db_conn, _csv_file(tmp_path, loc_rows(3)), now=NOW)
    data = neis_rows(3)
    data[1]["SCHUL_NM"] = "합성1개명초등학교"  # 이름만 바뀜 → 좌표 유지
    data[2]["ORG_RDNMA"] = "부산광역시 해운대구 합성로 200"  # 주소가 바뀜 → 좌표는 남기되 쓰지 않음(재확인 대상)
    _schools(db_conn, data)
    repo = SchoolRepository(db_conn)
    assert repo.get("7150001")["lat"] == 35.17 and repo.get("7150002")["lat"] == 35.17  # 값은 지우지 않는다
    found = {r["id"]: r for r in repo.search(limit=10)}
    assert (found["7150001"]["lat"], found["7150001"]["location_stale"]) == (35.17, False)
    assert (found["7150002"]["lat"], found["7150002"]["lng"], found["7150002"]["location_stale"]) == (None, None, True)
    # 바뀐 주소로는 위치 자료와 맞지 않으므로, 다음 연결은 설명되지 않은 좌표 상실로 거부된다(사람 확인 필요).
    with pytest.raises(CollectError) as err:
        sl.link(db_conn, _csv_file(tmp_path, loc_rows(3), "again.csv"), now=NOW)
    assert err.value.code == "SOURCE_MISSING_EXISTING"


def test_migration_0010_constraints(db_conn):
    db_conn.execute("INSERT INTO schools (id, office_code, name, level, address, source_id) VALUES ('X1', 'C10', '합성', 'other', '합성', 'DATA-05')")
    import psycopg
    with pytest.raises(psycopg.errors.CheckViolation):  # 출처 없는 좌표는 저장할 수 없다
        db_conn.execute("UPDATE schools SET lat = 35.1, lng = 129.1 WHERE id = 'X1'")
    source = db_conn.execute("SELECT name, url FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone()
    assert source == {"name": "전국초중등학교위치표준데이터", "url": "https://www.data.go.kr/data/15021148/standard.do"}


# ── 반경 2km 직선거리 ──
def test_radius_2km_boundary_with_straight_distance():
    origin = LatLng(35.1798, 129.0750)
    north = lambda m: LatLng(origin.lat + m / 111_195.08, origin.lng)  # noqa: E731
    assert straight_distance_m(origin, north(1999)) <= 2000 < straight_distance_m(origin, north(2001))
    east = LatLng(origin.lat, origin.lng + 2000 / (111_195.08 * math.cos(math.radians(origin.lat))))
    assert straight_distance_m(origin, east) == pytest.approx(2000, abs=1)


# ── 실제 원천 파일(있을 때만) ──
real_csv = pytest.mark.skipif(not REAL_CSV.exists(), reason="실제 위치 CSV 없음(data/raw/schools)")
real_neis = pytest.mark.skipif(not REAL_NEIS.exists(), reason="실제 NEIS 원본 응답 없음(data/raw/schools)")


@real_csv
def test_real_location_file():
    text, digest = sl.read_text(REAL_CSV)
    assert digest == REAL_CSV_SHA256
    got = sl.parse(text, digest)
    assert got.stats == {"total": 12004, "busan": 615, "usable": 615} and dict(got.base_dates) == {"2026-10-01": 615}
    levels = {lvl: sum(r.level == lvl for r in got.rows) for lvl in ("elementary", "middle", "high")}
    assert levels == {"elementary": 302, "middle": 171, "high": 142}
    assert all(r.address_key for r in got.rows)


def _real_neis_rows() -> list[dict]:
    saved = json.loads(REAL_NEIS.read_text(encoding="utf-8"))
    pages = {p["pIndex"]: json.dumps(p["body"], ensure_ascii=False).encode("utf-8") for p in saved["pages"]}

    class Replay(NeisClient):
        def _get(self, service, filters, page):
            return pages[page]

    return list(Replay(SecretStr("replay-no-network"), page_size=saved["pSize"]).rows(saved["service"], saved["filters"]))


@real_neis
def test_real_neis_response_parses_through_client():
    # 과거 건수를 고정하지 않고, 원천에서 직접 센 값과 정제 결과가 맞는지 본다.
    saved = json.loads(REAL_NEIS.read_text(encoding="utf-8"))
    total = saved["pages"][0]["body"]["schoolInfo"][0]["head"][0]["list_total_count"]
    rows = _real_neis_rows()  # 실제 응답을 클라이언트의 페이지·건수 검사로 그대로 읽는다(네트워크 없음)
    assert len(rows) == total and all(set(sc.FIELDS) <= set(r) for r in rows)
    coded = [r for r in rows if (r["SD_SCHUL_CODE"] or "").strip()]
    got = sc.extract(type("C", (), {"rows": lambda self, s, f: iter(rows)})(), {n: "x" for n in sc.DISTRICTS}, TODAY)
    assert got.stats["valid"] == len(coded) and got.stats["invalid"] == 0  # 학교 코드가 있으면 모두 저장(주소 없음 포함, S4)
    assert got.stats["held_no_code"] == len(rows) - len(coded) == len(got.held)
    assert got.stats["no_address"] == sum(not (r["ORG_RDNMA"] or "").strip() for r in coded)
    assert {r.name for r in got.rows if r.address is None} >= {"한국과학영재학교"}
    assert got.stats["planned"] == sum(bool(r.founded_on and r.founded_on > TODAY) for r in got.rows)


@real_csv
@real_neis
def test_real_data_link_rate_and_reasons():
    rows = _real_neis_rows()
    got = sc.extract(type("C", (), {"rows": lambda self, s, f: iter(rows)})(), {}, TODAY)
    schools = [{"id": r.id, "name": r.name, "level": r.level, "address": r.address, "establishment_type": r.establishment_type,
                "founded_on": r.founded_on} for r in got.rows]
    text, digest = sl.read_text(REAL_CSV)
    result = sl.match(schools, sl.parse(text, digest).rows, TODAY)
    assert len(result.links) + len(result.unlinked) == len(schools)  # 모든 학교가 연결 또는 사유 하나
    no_address = [s for s in schools if s["address"] is None]
    assert no_address and all(s["id"] in result.unlinked for s in no_address)  # 주소 없는 학교는 이름만으로 연결하지 않는다
    assert all(result.unlinked[s["id"]] == "address_missing" for s in no_address if s["level"] in ("elementary", "middle", "high"))
    linked = {l.school_id: l.row for l in result.links}
    by_name = {}
    for s in schools:
        by_name.setdefault(s["name"], []).append(s["id"])
    assert all(sid in linked for sid in by_name["송정초등학교"])  # 동명 2곳 모두 자기 주소로 연결
    assert len({l.row.record_id for l in result.links}) == 603
