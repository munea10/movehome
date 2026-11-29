"""Regressions for waste scope, school coordinates, and invalid Kakao pages."""
import psycopg
import pytest
from psycopg.rows import dict_row

from app import map_service as ms
from app.collectors import CollectError
from app.collectors import school_locations as sl
from app.db.migrate import load_migrations, migrate
from app.repositories import SchoolRepository
from app.waste_areas import classify
from tests.test_data05_06_round4 import NOW, collect, coords, csv_file, exposed, loc_rows, neis_rows
from tests.test_map_service import CENTER, body, place_doc, service


@pytest.mark.parametrize("query,target,expected", [
    ("기장읍", "기장읍(동부리, 서부리), 철마면(와여리) 제외 (타종수거)", "uncertain"),
    ("동부리", "기장읍(동부리, 서부리), 철마면(와여리) 제외 (타종수거)", "excluded"),
    ("기장읍", "기장읍 제외", "excluded"),
    ("동부리", "기장읍[동부리 제외]", "excluded"),
    ("기장읍", "기장읍[동부리 제외]", "uncertain"),
    ("초량동", "초량동 일부 제외", "uncertain"),
    ("초량동", "초량동[수정동 제외", "uncertain"),
    ("수정동", "초량동([수정동)] 제외", "uncertain"),
    ("초량동", "초량(일부)동", "uncertain"),
    ("초량동", "초량(일부)동 제외", "uncertain"),
    ("초량동", "초량동, 수정동", "applies"),
])
def test_waste_scope(query, target, expected):
    assert classify(query, "1구역", target)[0] == expected


def test_location_automatic_updates_cannot_move_past_the_original_anchor(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    for north_m in (400, 800, 1200):
        rows = loc_rows(3)
        rows[0]["위도"] = f"{35.17 + north_m / 111_195.08:.8f}"
        sl.link(db_conn, csv_file(tmp_path, rows, f"location-{north_m}.csv"), now=NOW)
        saved = coords(db_conn)
        assert saved["lat"] == pytest.approx(35.17 + 400 / 111_195.08, abs=1e-8)
        assert saved["location_review"] == ("COORDINATE_JUMP" if north_m > 500 else None)


@pytest.mark.parametrize("same_address", ["부산 해운대구 합성로0 (합성동)", "부산해운대구합성로0"])
def test_spelling_only_neis_refresh_keeps_location_available_before_relink(db_conn, tmp_path, same_address):
    data = neis_rows(3)
    collect(db_conn, data)
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    original = coords(db_conn)
    data[0]["ORG_RDNMA"] = same_address
    collect(db_conn, data)
    assert exposed(db_conn)["lat"] == original["lat"]
    assert not exposed(db_conn)["location_stale"]
    assert exposed(db_conn)["district_code"] == "26350"
    assert coords(db_conn)["location_file_sha256"] == original["location_file_sha256"]
    assert "7150000" in {row["id"] for row in SchoolRepository(db_conn).near(35.17, 129.07, 2000, today=NOW.date())}

    data[0]["ORG_RDNMA"] = "부산 해운대구 합성로 77"
    collect(db_conn, data)
    assert exposed(db_conn)["lat"] is None and exposed(db_conn)["location_stale"]
    assert "7150000" not in {row["id"] for row in SchoolRepository(db_conn).near(35.17, 129.07, 2000, today=NOW.date())}


@pytest.mark.parametrize("address", ["서울강남구테헤란로1", "경남양산시물금읍합성로1", "서울특별시중구세종대로1"])
def test_foreign_region_with_no_spaces_keeps_existing_snapshot(db_conn, address):
    data = neis_rows(3)
    collect(db_conn, data)
    before = db_conn.execute("SELECT * FROM schools ORDER BY id").fetchall()
    data[1]["ORG_RDNMA"] = address
    with pytest.raises(CollectError) as error:
        collect(db_conn, data)
    assert error.value.code == "SOURCE_REGION_MISMATCH"
    assert db_conn.execute("SELECT * FROM schools ORDER BY id").fetchall() == before


@pytest.mark.parametrize("bad", [
    body([], total=3, is_end=False),
    body([place_doc(1, CENTER)], total=0),
    body([place_doc(1, CENTER) | {"place_name": "\u200b\u2800\ufe0f\u2060"}]),
    body([place_doc(1, CENTER) | {"place_name": "\u2800" * 200 + "합성장소"}]),
])
def test_kakao_malformed_page_is_not_reused(bad):
    good = body([place_doc(1, CENTER)])
    svc, transport = service((200, bad), (200, good), ttl=60)
    with pytest.raises(ms.MapError) as error:
        svc.nearby("CE7", CENTER, 100)
    assert error.value.code == "MAP_BAD_RESPONSE"
    recovered = svc.nearby("CE7", CENTER, 100)
    assert recovered.complete and len(recovered.places) == 1
    assert svc.nearby("CE7", CENTER, 100) == recovered
    assert len(transport.calls) == 2


def test_kakao_reuses_valid_first_page_but_refetches_bad_second_page():
    first = body([place_doc(n, CENTER) for n in range(15)], total=16, is_end=False)
    bad = body([], total=16, is_end=False)
    last = body([place_doc(15, CENTER)], total=16)
    svc, transport = service((200, first), (200, bad), (200, last))
    with pytest.raises(ms.MapError, match="MAP_BAD_RESPONSE"):
        svc.nearby("CE7", CENTER, 100)
    assert svc.nearby("CE7", CENTER, 100).complete
    assert [params["page"] for _, params, _, _ in transport.calls] == ["1", "2", "2"]


def test_kakao_empty_result_is_valid_and_provider_cutoff_is_incomplete():
    svc, transport = service((200, body([])))
    result = svc.nearby("CE7", CENTER, 100)
    assert result.complete and not result.places
    assert svc.nearby("CE7", CENTER, 100) == result and len(transport.calls) == 1

    limited, _ = service((200, body([place_doc(1, CENTER)], total=45, pageable=1)))
    result = limited.nearby("CE7", CENTER, 100)
    assert not result.complete and result.reported_total == 45 and len(result.places) == 1


def test_anchor_upgrade_seeds_official_coordinates_only(pg_schema, tmp_path):
    with psycopg.connect(pg_schema[1], autocommit=True, row_factory=dict_row) as conn:
        assert migrate(conn, [m for m in load_migrations() if m.version <= "0014"])[-1] == "0014"
        collect(conn, neis_rows(3))
        conn.execute("""
            UPDATE schools SET lat = 35.17, lng = 129.07, location_address = address,
                location_source_id = CASE id WHEN '7150000' THEN 'DATA-05-LOC' ELSE 'DATA-05' END,
                location_record_id = replace(id, '715000', 'B000000'),
                location_base_date = '2026-10-01', location_file_sha256 = repeat('a', 64), location_linked_at = now()
            WHERE id IN ('7150000', '7150001')
        """)
        assert migrate(conn) == ["0015", "0016"]  # 0016(색인 작업 종류)은 학교 표와 무관
        assert migrate(conn) == []
        rows = conn.execute("SELECT location_anchor_lat, location_anchor_lng FROM schools ORDER BY id").fetchall()
        assert [tuple(r.values()) for r in rows] == [(35.17, 129.07), (None, None), (None, None)]

        rows = loc_rows(3)
        old = coords(conn, "7150001")
        result = sl.link(conn, csv_file(tmp_path, rows), now=NOW)
        assert result.stats["held_missing_anchor"] == 1
        held = coords(conn, "7150001")
        assert held["location_review"] == "COORDINATE_BASELINE_MISSING"
        assert exposed(conn, "7150001")["lat"] is None
        assert "7150001" not in {row["id"] for row in SchoolRepository(conn).near(35.17, 129.07, 2000, today=NOW.date())}
        for key in ("lat", "lng", "location_base_date", "location_file_sha256"):
            assert held[key] == old[key]
