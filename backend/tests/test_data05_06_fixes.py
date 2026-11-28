"""Codex 독립 검증 결함 6건(S1~S4, M1·M2) 재현 테스트. 수정 전 코드에서 실패하고 수정 후 통과해야 한다. 모든 값은 합성이다."""
import hashlib
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from app import map_service as ms
from app.collectors import CollectError
from app.collectors import school_locations as sl
from app.collectors import schools as sc
from app.repositories import SchoolRepository
from tests.fake_neis import FakeNeis, paged, school
from tests.test_map_service import CENTER, body, offset, place_doc, service
from tests.test_school_locations import loc, to_csv

NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
TODAY = date(2026, 11, 28)


def neis_rows(n: int) -> list[dict]:
    return [school(i) for i in range(n)]


def loc_rows(n: int, **kw) -> list[dict]:
    return [loc(i, name=f"합성{i}초등학교", **kw) for i in range(n)]


def csv_file(tmp_path: Path, rows: list[dict], name: str = "loc.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(to_csv(rows).encode("utf-8-sig"))
    return path


def collect(conn, data):
    return sc.collect(conn, FakeNeis(paged(data, 100)), now=NOW)


def state(conn) -> list[dict]:
    return conn.execute("SELECT * FROM schools ORDER BY id").fetchall()


def exposed(conn) -> dict[str, dict]:
    return {r["id"]: r for r in SchoolRepository(conn).search(limit=1000)}


# ── S1: 좌표 연결 도중 NEIS 수집이 주소를 바꾸면 이전 좌표가 새 주소의 좌표로 노출되던 결함 ──
def test_s1_school_collect_during_link_cannot_expose_old_coordinates(db_conn, pg_schema, tmp_path, monkeypatch):
    _, url = pg_schema
    collect(db_conn, neis_rows(3))
    moved = neis_rows(3)
    moved[0]["ORG_RDNMA"] = "부산광역시 해운대구 합성로 200"  # 학교 0의 주소가 바뀐다(이전)
    original = sl.match
    outcome = {}

    def match_then_collect(*args, **kwargs):
        result = original(*args, **kwargs)  # 기존 주소로 연결 후보를 만든 직후
        with psycopg.connect(url, autocommit=True, row_factory=dict_row) as other:
            try:
                collect(other, moved)  # 다른 프로세스의 NEIS 수집
                outcome["collect"] = "succeeded"
            except CollectError as exc:
                outcome["collect"] = exc.code
        return result

    monkeypatch.setattr(sl, "match", match_then_collect)
    try:
        sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
        outcome["link"] = "succeeded"
    except CollectError as exc:
        outcome["link"] = exc.code
    row = exposed(db_conn)["7150000"]
    # 위치 자료의 주소(합성로 0)와 다른 현재 주소(합성로 200)에 좌표가 유효한 것으로 보이면 안 된다.
    if row["address"] != "부산광역시 해운대구 합성로 0":
        assert row["lat"] is None, outcome
    # 수집 상태가 일관돼야 한다: 진행 중으로 남은 작업이 없고, 성공한 작업 기록은 실제 반영과 맞는다.
    jobs = db_conn.execute("SELECT status, failure_code FROM collection_jobs ORDER BY created_at").fetchall()
    assert all(j["status"] in ("succeeded", "failed") for j in jobs)
    assert "ABANDONED" not in {j["failure_code"] for j in jobs}, outcome  # 실행 중인 다른 작업을 '중단됨'으로 덮어쓰지 않는다


def test_s1_address_changed_outside_collector_rejects_link(db_conn, pg_schema, tmp_path, monkeypatch):
    _, url = pg_schema
    collect(db_conn, neis_rows(3))
    original = sl.match

    def match_then_edit(*args, **kwargs):
        result = original(*args, **kwargs)
        with psycopg.connect(url, autocommit=True) as other:  # 잠금을 거치지 않는 변경(관리 작업 등)
            other.execute("UPDATE schools SET address = '부산광역시 해운대구 합성로 300' WHERE id = '7150001'")
        return result

    monkeypatch.setattr(sl, "match", match_then_edit)
    with pytest.raises(CollectError) as err:
        sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    assert err.value.code == "SOURCE_CHANGED"
    assert all(r["lat"] is None for r in state(db_conn))  # 아무 좌표도 반영하지 않는다
    assert db_conn.execute("SELECT collected_at FROM data_sources WHERE id = 'DATA-05-LOC'").fetchone()["collected_at"] is None


# ── S2: C10 학교에 타 지역 주소가 오면 부산 학교 주소를 덮어쓰던 결함 ──
@pytest.mark.parametrize("address", ["서울특별시 강남구 합성로 1", "서울 강남구 합성로 1", "경상남도 양산시 합성로 1", "경남 양산시 합성로 1"])
def test_s2_other_region_address_rejects_everything(db_conn, address):
    collect(db_conn, neis_rows(3))
    before = state(db_conn)
    source = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05'").fetchone()
    data = neis_rows(3)
    data[1]["ORG_RDNMA"] = address
    with pytest.raises(CollectError) as err:
        sc.collect(db_conn, FakeNeis(paged(data, 100)), now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert err.value.code == "SOURCE_REGION_MISMATCH" and err.value.stats["other_region_address"] == 1
    assert state(db_conn) == before
    assert db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05'").fetchone() == source


def test_s2_busan_short_form_and_unknown_address_are_not_other_region():
    rows = [sc.normalize(school(1, ORG_RDNMA="부산 사상구 합성대로 650"), {"사상구": "26530"}, TODAY),
            sc.normalize(school(2, ORG_RDNMA=None), {}, TODAY), sc.normalize(school(3, ORG_RDNMA="합성로 1"), {}, TODAY)]
    assert [(r.district_code, r.address) for r in rows] == [("26530", "부산 사상구 합성대로 650"), (None, None), (None, "합성로 1")]


# ── S3: 같은 학교명·주소에 멀리 떨어진 좌표가 오면 그대로 반영하던 결함 ──
def test_s3_large_coordinate_jump_is_held_for_review(db_conn, tmp_path):
    collect(db_conn, neis_rows(3))
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)
    before = db_conn.execute("SELECT * FROM schools WHERE id = '7150000'").fetchone()
    jumped = loc_rows(3)
    jumped[0]["위도"] = f"{35.17 + 24_400 / 111_195.08:.8f}"  # 약 24.4km 북쪽(다른 학교 좌표)
    jumped[1]["위도"] = "35.1701"  # 약 11m: 정밀도 보정
    result = sl.link(db_conn, csv_file(tmp_path, jumped, "jump.csv"), now=NOW)
    after = db_conn.execute("SELECT * FROM schools WHERE id = '7150000'").fetchone()
    assert (after["lat"], after["lng"], after["location_record_id"], after["location_base_date"], after["location_file_sha256"]) == (
        before["lat"], before["lng"], before["location_record_id"], before["location_base_date"], before["location_file_sha256"])
    assert after["location_review"] == "COORDINATE_JUMP" and result.stats["held_coordinate_jump"] == 1
    assert SchoolRepository(db_conn).get("7150001")["lat"] == 35.1701 and result.stats["linked_updated"] == 1


# ── S4: 주소 없는 실제 학교 제외·개교 예정 학교 처리 ──
def test_s4_school_without_address_is_stored_as_unknown_and_not_linked_by_name(db_conn, tmp_path):
    data = neis_rows(3)
    data[2]["ORG_RDNMA"] = None  # 실제: 한국과학영재학교 등 7곳
    result = collect(db_conn, data)
    assert result.stats["valid"] == 3 and result.stats["no_address"] == 1
    row = db_conn.execute("SELECT address, district_code, address_status FROM schools WHERE id = '7150002'").fetchone()
    assert row == {"address": None, "district_code": None, "address_status": "missing"}
    linked = sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)  # 위치 자료에 같은 이름이 있어도
    assert linked.matched.unlinked == {"7150002": "address_missing"} and SchoolRepository(db_conn).get("7150002")["lat"] is None


def test_s4_blank_code_rows_keep_exclusion_evidence():
    data = neis_rows(2) + [school(9, SD_SCHUL_CODE="       ", SCHUL_NM="(가칭)합성초등학교", FOND_YMD="20290301")]
    got = sc.extract(FakeNeis(paged(data, 100)), {}, TODAY)
    assert got.stats["held_no_code"] == 1 and [(h.name, h.founded_on) for h in got.held] == [("(가칭)합성초등학교", date(2029, 3, 1))]


def test_s4_planned_school_excluded_from_operating_radius_query(db_conn, tmp_path):
    data = neis_rows(3)
    data[1]["FOND_YMD"] = "20270301"  # 개교 예정
    collect(db_conn, data)
    sl.link(db_conn, csv_file(tmp_path, loc_rows(3)), now=NOW)  # 합성 좌표는 모두 35.17·129.07
    found = SchoolRepository(db_conn).near(35.17, 129.07, 2000, today=TODAY)
    assert [r["id"] for r in found] == ["7150000", "7150002"] and all(r["distance_m"] == 0 for r in found)
    assert SchoolRepository(db_conn).get("7150001")["opening_status"] == "planned"


# ── M1: 같은 장소 ID가 두 번 오면 고유 1건인데 complete=True가 되던 결함 ──
def test_m1_duplicate_place_ids_mark_incomplete():
    doc = place_doc(1, CENTER)
    result = service((200, body([doc, dict(doc)], total=2)))[0].nearby("CE7", CENTER, 100)
    assert len(result.places) == 1 and result.complete is False and result.quality["duplicates"] == 1


# ── M2: HTTP 200·documents:[null] 응답이 캐시되어 재사용되던 결함 ──
def test_m2_invalid_documents_are_not_cached():
    good = body([place_doc(1, offset(CENTER, east_m=10))])
    svc, transport = service((200, {"meta": {"total_count": 1, "pageable_count": 1, "is_end": True}, "documents": [None]}), (200, good))
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 100)
    assert err.value.code == "MAP_BAD_RESPONSE"
    assert len(svc.nearby("CE7", CENTER, 100).places) == 1 and len(transport.calls) == 2  # 다시 요청해 올바른 응답을 받는다


def test_csv_sha_helper_is_stable(tmp_path):
    path = csv_file(tmp_path, loc_rows(1))
    assert sl.read_text(path)[1] == hashlib.sha256(path.read_bytes()).hexdigest()
