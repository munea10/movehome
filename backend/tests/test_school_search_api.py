"""학교 조회 API(FR-015·016, POST /api/schools/search) 집중 테스트. 학교·역·좌표는 모두 합성 값이며 외부 API를 부르지 않는다."""
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import map_service as ms
from app.collectors import school_locations as sl
from app.collectors import schools as sc
from app.main import create_app
from tests.conftest import make_settings
from tests.fake_neis import FakeNeis, paged, school
from tests.test_school_locations import loc, to_csv

NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
ORIGIN = (35.17, 129.07)
KEY = "synthetic-kakao-rest-key-DO-NOT-USE-0123"


def north(m: float) -> str:
    return f"{ORIGIN[0] + m / 111_195.08:.10f}"


@pytest.fixture
def seeded(db_conn, tmp_path):
    """합성 학교 9곳: 거리·학교급·개교 예정·재검토·주소 변경·좌표 없음을 섞는다."""
    specs = [  # (i, 학교종류, 북쪽 거리 m, 설립일)
        (0, "초등학교", 300, "19900301"), (1, "중학교", 1200, "19900301"), (2, "고등학교", 1999.9, "19900301"),
        (3, "초등학교", 2000.1, "19900301"), (4, "특수학교", 100, "19900301"), (5, "초등학교", 400, "20270301"),
        (6, "중학교", 500, "19900301"), (7, "고등학교", 600, "19900301"), (8, "초등학교", None, "19900301"),
    ]
    neis = [school(i, kind=kind, FOND_YMD=founded) for i, kind, _, founded in specs]
    sc.collect(db_conn, FakeNeis(paged(neis, 100)), now=NOW)
    level = {"초등학교": "초등학교", "중학교": "중학교", "고등학교": "고등학교"}
    rows = [loc(i, name=f"합성{i}{kind}", level=level[kind], lat=north(m), lng=str(ORIGIN[1]))
            for i, kind, m, _ in specs if m is not None and kind in level]
    path = tmp_path / "loc.csv"
    path.write_bytes(to_csv(rows).encode("utf-8-sig"))
    sl.link(db_conn, path, now=NOW)
    # 6: 재검토 대상(검증 좌표가 있어도 쓰지 않음), 7: 연결 뒤 주소가 실질적으로 바뀜(이전 좌표 노출 금지)
    db_conn.execute("""UPDATE schools SET location_review = 'COORDINATE_JUMP', location_review_lat = 35.4, location_review_lng = 129.07,
                       location_review_record_id = 'B999', location_review_shift_m = 25000, location_review_at = now() WHERE id = '7150006'""")
    db_conn.execute("UPDATE schools SET address = '부산광역시 해운대구 합성로 777' WHERE id = '7150007'")
    # 통합 스키마(0006)에서는 좌표가 검증된 역만 위치 검색에 쓴다: 합성 역도 검증된 좌표로 넣는다.
    db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, coord_status, coord_match, coord_source_id) VALUES
                       ('S1', '합성역', '1호선', %s, %s, 'DATA-03', 'verified', 'same_source', 'DATA-03'),
                       ('S2', '합성역', '2호선', %s, %s, 'DATA-03', 'verified', 'same_source', 'DATA-03'),
                       ('S3', '먼동명역', '1호선', 35.10, 129.00, 'DATA-03', 'verified', 'same_source', 'DATA-03'),
                       ('S4', '먼동명역', '3호선', 35.30, 129.20, 'DATA-03', 'verified', 'same_source', 'DATA-03')""",
                    (ORIGIN[0], ORIGIN[1], ORIGIN[0] + 0.0005, ORIGIN[1]))
    return db_conn


@pytest.fixture
def api(pg_schema):
    with TestClient(create_app(make_settings(database_url=pg_schema[1]))) as client:
        yield client


def post(api, query="합성역", radius=2000, **extra):
    return api.post("/api/schools/search", json={"query": query, "radiusM": radius, **extra})


def test_not_collected_is_data_unavailable_not_empty(db_conn, api):
    res = post(api)
    assert res.status_code == 503 and res.json()["code"] == "DATA_UNAVAILABLE" and res.json()["retryable"] is False


def test_station_query_returns_operating_k12_within_radius_sorted(seeded, api):
    body = post(api).json()
    assert body["locationFound"] is True and body["location"]["label"] == "합성역" and body["radiusM"] == 2000
    got = [(s["id"], s["level"], s["distanceM"]) for s in body["schools"]]
    # 0(300m)·1(1200m)·2(1999.9m)만: 3은 2000.1m(반올림 전 값으로 제외), 4 특수학교, 5 개교 예정, 6 재검토, 7 주소 변경, 8 좌표 없음
    assert got == [("7150000", "elementary", 300), ("7150001", "middle", 1200), ("7150002", "high", 2000)]
    first = body["schools"][0]
    assert set(first) == {"id", "name", "level", "address", "establishmentType", "coeducation", "website", "distanceM", "center"}
    assert first["center"]["lat"] == pytest.approx(float(north(300)))
    assert {s["title"] for s in body["sources"]} >= {"학교기본정보", "전국초중등학교위치표준데이터", "도시철도 역명정보"}  # DATA-03 이름은 0006에서 공식 이름으로 바뀜
    cov = body["coverage"]
    # 개교 예정(5) 제외 초·중·고 7곳 중 좌표를 쓸 수 없는 곳: 6 재검토·7 주소 변경·8 좌표 없음
    assert cov == {"schoolsTotal": 7, "unlocatedSchools": 3, "addressMissing": 0}


def test_expanded_radius_includes_boundary_school(seeded, api):
    ids = [s["id"] for s in post(api, radius=5000).json()["schools"]]
    assert ids == ["7150000", "7150001", "7150002", "7150003"]


def test_school_name_resolves_location(seeded, api):
    body = post(api, query="합성1중학교").json()
    assert body["location"]["label"] == "합성1중학교" and body["schools"][0]["id"] == "7150001"


def test_ambiguous_station_name_is_not_used_and_no_geocoder(seeded, api):
    res = post(api, query="먼동명역")  # 같은 이름의 역이 멀리 떨어져 있어 하나로 정하지 않는다
    assert res.status_code == 503 and res.json()["code"] == "GEOCODER_UNAVAILABLE"


def test_unknown_address_without_kakao_is_clear_error_not_fake_location(seeded, api):
    res = post(api, query="부산광역시 해운대구 합성로 999")
    assert res.status_code == 503 and res.json()["code"] == "GEOCODER_UNAVAILABLE"
    assert "합성로" not in res.text  # 입력 주소를 되풀이하지 않는다


class Transport:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), 0

    def __call__(self, url, headers, timeout_s):
        self.calls += 1
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, BaseException):
            raise item
        return item[0], json.dumps(item[1], ensure_ascii=False).encode()


def with_kakao(api, transport):
    client = ms.KakaoLocalClient(SecretStr(KEY), transport=transport, cache=ms.TtlCache(60, 10), daily_limit=ms.DailyLimit(10))
    api.app.state.map_service = ms.MapService(client)


def address_body(docs):
    return {"meta": {"total_count": len(docs), "pageable_count": len(docs), "is_end": True}, "documents": docs}


def test_geocoded_address_and_not_found(seeded, api):
    doc = {"address_name": "부산 해운대구 합성동 1", "address_type": "REGION_ADDR", "x": str(ORIGIN[1]), "y": north(1000),
           "address": {"region_1depth_name": "부산", "region_2depth_name": "해운대구", "b_code": "2635010500"}, "road_address": None}
    with_kakao(api, Transport((200, address_body([doc]))))
    body = post(api, query="부산 해운대구 합성동 1").json()
    assert body["locationFound"] and body["location"]["label"] == "부산 해운대구 합성동 1"
    # 1000m 북쪽 기준 거리: 1→200m, 0→700m, 2→999.9m, 3→1000.1m(모두 2km 안, 거리순)
    assert [s["id"] for s in body["schools"]] == ["7150001", "7150000", "7150002", "7150003"]
    assert "지도·생활시설 위치" in {s["title"] for s in body["sources"]}
    with_kakao(api, Transport((200, address_body([]))))
    missing = post(api, query="부산 없는주소 1").json()
    assert missing == {"locationFound": False, "location": None, "radiusM": 2000, "schools": [], "sources": missing["sources"],
                       "coverage": missing["coverage"]}


def test_kakao_timeout_is_retryable_map_error(seeded, api):
    with_kakao(api, Transport(TimeoutError(), TimeoutError()))
    res = post(api, query="부산 해운대구 어딘가 1")
    assert res.status_code == 503 and res.json() == {"code": "MAP_UNAVAILABLE", "message": res.json()["message"], "retryable": True}


def test_production_blocks_kakao_rest():
    settings = make_settings(app_env="production", session_cookie_secure=True, kakao_local_enabled=True, kakao_rest_api_key=KEY)
    svc = ms.MapService.from_settings(settings, transport=lambda *a: pytest.fail("called"))
    with pytest.raises(ms.MapError) as err:
        svc.geocode("부산 해운대구")
    assert not svc.available and err.value.code == "MAP_BLOCKED"


@pytest.mark.parametrize("payload", [
    {"query": "합성역", "radiusM": 3000}, {"query": "", "radiusM": 2000}, {"query": "합성\x00역", "radiusM": 2000},
    {"query": "가" * 101, "radiusM": 2000}, {"query": "합성역", "radiusM": 2000, "extra": 1}, {"radiusM": 2000},
])
def test_invalid_input(seeded, api, payload):
    res = api.post("/api/schools/search", json=payload)
    assert res.status_code == 400 and res.json()["code"] == "INVALID_INPUT"
