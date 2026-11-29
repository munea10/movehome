"""Codex 독립 검증 잔여 결함(4차) 재현 테스트. 수정 전 코드에서 실패하고 수정 후 통과해야 한다. 모든 값은 합성이다."""
from datetime import date, datetime, timezone

import pytest

from app import map_service as ms
from app.collectors import CollectError
from app.collectors import school_locations as sl
from app.collectors import schools as sc
from app.repositories import SchoolRepository
from tests.fake_neis import FakeNeis, paged, school
from tests.test_data05_06_fixes import csv_file, loc_rows, neis_rows
from tests.test_map_service import CENTER, body, offset, place_doc, service

NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
JUMP_LAT = f"{35.17 + 24_400 / 111_195.08:.8f}"  # 약 24.4km 북쪽


def collect(conn, data):
    return sc.collect(conn, FakeNeis(paged(data, 100)), now=NOW)


def coords(conn, school_id="7150000") -> dict:
    return conn.execute(
        """SELECT lat, lng, location_record_id, location_base_date, location_file_sha256, location_review, location_review_lat
           FROM schools WHERE id = %s""", (school_id,)).fetchone()


def exposed(conn, school_id="7150000") -> dict:
    return {r["id"]: r for r in SchoolRepository(conn).search(limit=1000)}[school_id]


def jumped_rows(**kw) -> list[dict]:
    rows = loc_rows(3, **kw)
    rows[0]["위도"] = JUMP_LAT
    return rows


# ── 1. 좌표 검토 우회(High) ──
def test_r1_address_notation_change_cannot_release_held_jump(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    sl.link(db_conn, csv_file(tmp_path, jumped_rows(), "jump.csv"), now=NOW)  # 보류
    verified = coords(db_conn)
    assert verified["location_review"] == "COORDINATE_JUMP" and verified["lat"] == 35.17
    data = neis_rows(3)
    data[0]["ORG_RDNMA"] = "부산광역시 해운대구 합성로 0 (합성동)"  # 괄호 부기만 추가(정규화 키는 같음)
    collect(db_conn, data)
    rows = jumped_rows()
    rows[0]["소재지도로명주소"] = "부산광역시 해운대구 합성로 0 (합성동)"
    sl.link(db_conn, csv_file(tmp_path, rows, "jump2.csv"), now=NOW)
    after = coords(db_conn)
    assert (after["lat"], after["lng"], after["location_record_id"], after["location_file_sha256"]) == (
        verified["lat"], verified["lng"], verified["location_record_id"], verified["location_file_sha256"])
    assert after["location_review"] == "COORDINATE_JUMP"
    assert exposed(db_conn)["lat"] == 35.17  # 표기만 바뀐 주소이므로 검증된 좌표는 계속 쓸 수 있다


def test_r1_repeated_link_does_not_release_review(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    for i in range(2):
        result = sl.link(db_conn, csv_file(tmp_path, jumped_rows(), f"jump{i}.csv"), now=NOW)
        assert result.stats["held_coordinate_jump"] == 1
    assert coords(db_conn)["location_review"] == "COORDINATE_JUMP" and coords(db_conn)["lat"] == 35.17
    collect(db_conn, neis_rows(3))  # 단순 재수집
    assert coords(db_conn)["location_review"] == "COORDINATE_JUMP"


def test_r1_real_address_change_with_far_coordinate_is_held_and_old_coordinate_hidden(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    data = neis_rows(3)
    data[0]["ORG_RDNMA"] = "부산광역시 해운대구 합성로 77"  # 실제 주소 변경(이전 가능성)
    collect(db_conn, data)
    rows = jumped_rows()
    rows[0]["소재지도로명주소"] = "부산광역시 해운대구 합성로 77"  # 위치 자료도 새 주소, 그러나 24.4km 떨어진 좌표
    result = sl.link(db_conn, csv_file(tmp_path, rows, "moved.csv"), now=NOW)
    assert result.stats["held_coordinate_jump"] == 1
    after = coords(db_conn)
    assert after["lat"] == 35.17 and after["location_review"] == "COORDINATE_JUMP"  # 기존 좌표·출처 보존
    assert exposed(db_conn)["lat"] is None and exposed(db_conn)["location_stale"] is True  # 이전 좌표를 새 주소 위치로 노출하지 않음


# ── 2. 좌표 출처 기준일 ──
def test_r2_source_base_date_uses_applied_coordinates_only(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    rows = jumped_rows()
    rows[0]["데이터기준일자"] = "2026-11-01"  # 검토 보류 후보만 새 기준일
    result = sl.link(db_conn, csv_file(tmp_path, rows, "jump.csv"), now=NOW)
    source = db_conn.execute("SELECT base_date FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone()
    assert source["base_date"] == date(2026, 10, 1)  # 실제 저장 좌표의 최신 기준일
    assert db_conn.execute("SELECT max(location_base_date) AS d FROM schools").fetchone()["d"] == date(2026, 10, 1)
    assert result.job["base_date"] == date(2026, 11, 1)  # 입력 파일 기준일은 수집 이력에 따로 남긴다


# ── 3. 공백 없는 타 지역 주소 ──
@pytest.mark.parametrize("address", ["서울특별시중구 세종대로 110", "서울강남구 합성로 1", "경상남도양산시 합성로 1", "경남양산시 합성로 1",
                                     "전남광주통합특별시북구 합성로 1"])
def test_r3_compact_other_region_rejected(db_conn, address):
    collect(db_conn, neis_rows(3))
    before = db_conn.execute("SELECT * FROM schools ORDER BY id").fetchall()
    data = neis_rows(3)
    data[1]["ORG_RDNMA"] = address
    with pytest.raises(CollectError) as err:
        collect(db_conn, data)
    assert err.value.code == "SOURCE_REGION_MISMATCH"
    assert db_conn.execute("SELECT * FROM schools ORDER BY id").fetchall() == before


@pytest.mark.parametrize("address, region", [
    ("세종대로 110", "unknown"), ("광주로 5", "unknown"), ("대구로 1", "unknown"), ("부산진구 합성로 1", "unknown"),
    ("부산광역시중구 합성로 1", "busan"), ("부산 사상구 합성대로 650", "busan"), (None, "unknown"),
])
def test_r3_road_names_and_busan_not_flagged(address, region):
    assert sc.address_region(address) == region


# ── 4. 지도 메타 모순·잘못된 좌표 캐시 ──
def test_r4_pageable_greater_than_total_is_not_complete():
    docs = [place_doc(1, offset(CENTER, east_m=10))]
    svc, transport = service((200, body(docs, total=1, pageable=2)), (200, body(docs)))
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 100)
    assert err.value.code == "MAP_BAD_RESPONSE"
    assert svc.nearby("CE7", CENTER, 100).complete is True and len(transport.calls) == 2  # 모순 응답은 캐시되지 않는다


def test_r4_empty_page_with_is_end_false_is_not_complete():
    svc, _ = service((200, body([], total=0, is_end=False)))
    with pytest.raises(ms.MapError, match="MAP_BAD_RESPONSE"):
        svc.nearby("CE7", CENTER, 100)


@pytest.mark.parametrize("bad", [{"x": "abc"}, {"y": "NaN"}, {"x": "inf"}, {"y": "0"}, {"x": 129.1}, {"id": ""}, {"place_name": None}])
def test_r4_invalid_document_is_not_cached(bad):
    good = body([place_doc(1, offset(CENTER, east_m=10))])
    broken = body([dict(place_doc(1, offset(CENTER, east_m=10)), **bad)])
    svc, transport = service((200, broken), (200, good))
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 100)
    assert err.value.code == "MAP_BAD_RESPONSE"
    assert len(svc.nearby("CE7", CENTER, 100).places) == 1 and len(transport.calls) == 2


# ── 5. 반경 경계(반올림 전 거리로 판정) ──
# 정확히 100.0m는 부동소수점 계산에 따라 ±1e-9m가 생겨 경계를 결정할 수 없으므로 바로 안쪽·바깥쪽(±1mm)으로 확인한다.
@pytest.mark.parametrize("north_m, inside", [(99.9, True), (99.999, True), (100.001, False), (100.25, False), (100.49, False)])
def test_r5_radius_uses_unrounded_distance(north_m, inside):
    point = ms.LatLng(CENTER.lat + north_m / 111_195.08, CENTER.lng)
    assert ms.straight_distance_m(CENTER, point) == pytest.approx(north_m, abs=1e-3)
    result = service((200, body([place_doc(1, point)])))[0].nearby("CE7", CENTER, 100)
    assert (len(result.places) == 1) is inside
    if inside:
        assert result.places[0].distance_m == round(north_m)  # 표시용만 반올림
