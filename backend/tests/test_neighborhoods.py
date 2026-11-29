"""동네 추천·비교(FR-007·008·009, COMP-06) 집중 테스트. 행정동·전월세·역·시설은 모두 합성 값이다(실제 운영 응답 아님)."""
import pytest
from tests.session_client import SessionTestClient as TestClient

from app import neighborhoods as nb
from app.main import create_app
from app.map_service import LatLng
from tests.conftest import ALLOWED_ORIGIN, make_settings

BASE = LatLng(35.17, 129.07)


def at(north_m: float = 0, east_m: float = 0) -> LatLng:
    return LatLng(BASE.lat + north_m / 111_195.08, BASE.lng + east_m / (111_195.08 * 0.8180))


DONGS = [nb.Dong(f"26{i:08d}", f"합성{i}동", "해운대구", at(east_m=3000 * i), "TEST-DONG") for i in range(5)]


class FakeDongs:
    def __init__(self, dongs=DONGS, missing=None):
        self.list, self.missing = dongs, missing

    def dongs(self):
        if self.missing:
            raise nb.Missing(self.missing)
        return self.list


class FakeRent:
    def __init__(self, table=None, missing=None):
        self.table, self.missing = table or {}, missing

    def stat(self, dong, housing):
        if self.missing:
            raise nb.Missing(self.missing)
        found = self.table.get((dong.code, housing))
        return None if found is None else nb.RentStat(housing, found[0], found[1], found[2], "2025-12~2026-11", "DATA-02")


class FakeStations:
    def __init__(self, distances=None, missing=None):
        self.distances, self.missing = distances or {}, missing

    def nearest(self, center):
        if self.missing:
            raise nb.Missing(self.missing)
        dong = min(DONGS, key=lambda d: abs(d.center.lng - center.lng))
        d = self.distances.get(dong.code, 3000)
        return nb.StationHit(f"{dong.name}역", "1호선", d, LatLng(center.lat + d / 111_195.08, center.lng), "DATA-03")


class FakeFacilities:
    def __init__(self, counts=None, missing_after=None):
        self.counts, self.calls, self.missing_after = counts or {}, [], missing_after

    def search(self, code, center):
        self.calls.append((code, center))
        if self.missing_after is not None and len(self.calls) > self.missing_after:
            raise nb.Missing("FACILITIES_UNAVAILABLE")
        n, nearest = self.counts.get(code, (0, None))
        places = [(f"합성{code}{k}", (nearest or 0) + k, center) for k in range(min(n, 15))]
        return nb.FacilityHit(code, min(n, 15), n >= 15, nearest, places, "DATA-06")


def conditions(housing="monthly", deposit=1000, rent=60, facilities=("cafe",)):
    return {"workLocation": "합성역", "householdType": "single", "housingType": housing,
            "budget": {"depositMax": deposit, "monthlyRentMax": rent if housing == "monthly" else None}, "facilities": list(facilities)}


def sources(rent=None, stations=None, facilities=None, dongs=None):
    return nb.Sources(dongs or FakeDongs(), rent or FakeRent(), stations or FakeStations(), facilities or FakeFacilities())


# ── 점수 구성요소 ──
@pytest.mark.parametrize("housing, stat, budget, expected", [
    ("monthly", (800, 50, 10), (1000, 60), 1.0),  # 둘 다 예산 안
    ("monthly", (1000, 60, 10), (1000, 60), 1.0),  # 경계(같음)
    ("monthly", (1250, 50, 10), (1000, 60), 0.5),  # 보증금 125% → 0.5
    ("monthly", (800, 90, 10), (1000, 60), 0.0),  # 월세 150% → 0
    ("monthly", (0, 50, 10), (0, 60), 1.0),  # 보증금 상한 0이고 평균도 0
    ("monthly", (100, 50, 10), (0, 60), 0.0),  # 보증금 상한 0인데 평균 > 0
    ("jeonse", (20000, None, 10), (20000, None), 1.0),
    ("jeonse", (22000, None, 10), (20000, None), 0.8),  # 110% → 0.8
])
def test_budget_score(housing, stat, budget, expected):
    cond = conditions(housing, budget[0], budget[1])
    score, _ = nb.budget_score(cond, nb.RentStat(housing, stat[0], stat[1], stat[2], None, "DATA-02"))
    assert score == pytest.approx(expected)


@pytest.mark.parametrize("distance, expected", [(0, 1), (500, 1), (1250, 0.5), (1999.9, pytest.approx(0.0000667, abs=1e-5)), (2000, 0), (5000, 0)])
def test_station_score(distance, expected):
    assert nb.station_score(distance) == expected


def test_facility_score():
    full = nb.FacilityHit("cafe", 15, True, 0, [], "DATA-06")
    none = nb.FacilityHit("cafe", 0, False, None, [], "DATA-06")
    half = nb.FacilityHit("cafe", 15, True, 500, [], "DATA-06")
    assert nb.facility_score(full) == 1 and nb.facility_score(none) == 0 and nb.facility_score(half) == pytest.approx(0.8)


# ── 추천 ──
def full_rent(values):
    return FakeRent({(d.code, "monthly"): v for d, v in zip(DONGS, values)})


def test_top3_by_total_with_all_components():
    rent = full_rent([(800, 50, 10), (1300, 70, 10), (900, 55, 10), (700, 40, 10), (1000, 60, 10)])
    stations = FakeStations({DONGS[0].code: 1500, DONGS[1].code: 100, DONGS[2].code: 300, DONGS[3].code: 1800, DONGS[4].code: 600})
    facilities = FakeFacilities({"cafe": (15, 50)})
    result = nb.recommend(conditions(), sources(rent, stations, facilities))
    assert [i.dong.name for i in result["items"]] == ["합성2동", "합성4동", "합성0동"]
    assert result["complete"] is True and result["missing"] == []
    top = result["items"][0]
    assert set(top.components) == {"budget", "station", "facilities"} and 0 < top.total <= 1
    text = nb.reason(top, [])
    assert "합성2동" in text and "월세 평균 보증금 900만원·월세 55만원(표본 10건)" in text and "직선 300m" in text and "카페 15곳 이상" in text


def test_ties_break_by_station_distance_then_code():
    rent = full_rent([(800, 50, 10)] * 5)
    stations = FakeStations({d.code: 400 for d in DONGS} | {DONGS[3].code: 300})  # 모두 역 점수 1 → 동점, 거리로 3이 먼저
    result = nb.recommend(conditions(facilities=["subway-area"]), sources(rent, stations))
    assert [i.dong.code for i in result["items"]] == [DONGS[3].code, DONGS[0].code, DONGS[1].code]
    assert len({round(i.total, 9) for i in result["items"]}) == 1


def test_insufficient_rent_samples_excluded_and_counted():
    rent = full_rent([(800, 50, 2), (800, 50, 10), (800, 50, 10), None, (800, 50, 10)])
    result = nb.recommend(conditions(facilities=["subway-area"]), sources(rent, FakeStations({d.code: 400 for d in DONGS})))
    assert DONGS[0].code not in {i.dong.code for i in result["items"]} and result["excludedInsufficientRent"] == 2


def test_rent_missing_marks_incomplete_but_ranks_by_available():
    result = nb.recommend(conditions(), sources(FakeRent(missing="RENT_NOT_INTEGRATED"), FakeStations({DONGS[2].code: 100}),
                                                FakeFacilities({"cafe": (3, 200)})))
    assert result["complete"] is False and result["missing"] == ["RENT_NOT_INTEGRATED"]
    assert result["items"][0].dong.code == DONGS[2].code and all("budget" not in i.components for i in result["items"])
    assert "전월세 실거래 자료" in nb.reason(result["items"][0], result["missing"])


def test_no_dongs_or_no_components_is_unavailable():
    with pytest.raises(nb.RecommendUnavailable) as err:
        nb.recommend(conditions(), sources(dongs=FakeDongs(missing="ADMIN_DONGS_NOT_COLLECTED")))
    assert err.value.missing == ["ADMIN_DONGS_NOT_COLLECTED"]
    with pytest.raises(nb.RecommendUnavailable):
        nb.recommend(conditions(), sources(FakeRent(missing="RENT_NOT_INTEGRATED"), FakeStations(missing="STATIONS_NOT_COLLECTED")))


def test_facility_search_only_for_candidates_and_dropped_when_partial():
    rent = full_rent([(800, 50, 10)] * 5)
    facilities = FakeFacilities({"cafe": (5, 100), "park": (2, 300)})
    many = [nb.Dong(f"27{i:08d}", f"합성후보{i}동", "해운대구", at(north_m=1000 * i), "TEST-DONG") for i in range(10)]
    rent_many = FakeRent({(d.code, "monthly"): (800, 50, 10) for d in many})
    nb.recommend(conditions(facilities=["cafe", "park"]), sources(rent_many, FakeStations(), facilities, FakeDongs(many)))
    assert len(facilities.calls) == nb.CANDIDATES * 2  # 상위 후보만 검색(호출량 제한)
    partial = FakeFacilities({"cafe": (5, 100)}, missing_after=3)
    result = nb.recommend(conditions(), sources(rent, FakeStations(), partial))
    assert result["missing"] == ["FACILITIES_UNAVAILABLE"] and result["complete"] is False
    assert all("facilities" not in i.components and not i.facilities for i in result["items"])


def test_mapped_rent_provider_weighted_average():
    lookup = {("26350", "합성동A", "monthly"): (1000, 50, 3, "2025-12~2026-11"), ("26350", "합성동B", "monthly"): (2000, 80, 1, "2025-12~2026-11")}
    provider = nb.MappedRentProvider({DONGS[0].code: [("26350", "합성동A"), ("26350", "합성동B"), ("26350", "없는동")]},
                                     lambda dc, name, h: lookup.get((dc, name, h)))
    stat = provider.stat(DONGS[0], "monthly")
    assert (stat.avg_deposit, stat.avg_monthly, stat.samples, stat.period) == (1250, 58, 4, "2025-12~2026-11")
    assert provider.stat(DONGS[1], "monthly") is None  # 연계표에 없는 행정동은 임의로 채우지 않는다


def test_compare_monthly_and_jeonse_with_session_facilities():
    rent = FakeRent({(DONGS[0].code, "monthly"): (800, 50, 10), (DONGS[0].code, "jeonse"): (20000, None, 7)})
    result = nb.compare([DONGS[0].code, DONGS[1].code], {"facilities": ["cafe", "subway-area"]},
                        sources(rent, FakeStations({DONGS[0].code: 250}), FakeFacilities({"cafe": (4, 120)})))
    first, second = result["items"]
    assert first["rent"] == {"avgMonthly": 50, "avgDeposit": 800, "monthlySamples": 10, "jeonseAvgDeposit": 20000, "jeonseSamples": 7,
                             "period": "2025-12~2026-11", "complete": True, "unlinkedTransactions": None}  # 부분 통계 표시(통합 후 추가)
    assert second["rent"] is None  # 자료 없음
    assert first["station"]["distanceM"] == 250 and first["facilityCounts"] == {"cafe": 4}
    with pytest.raises(KeyError):
        nb.compare(["2600000099", DONGS[0].code], None, sources())


# ── API(합성 제공자 주입, 테스트 DB 임시 스키마) ──
@pytest.fixture
def api(db_conn, pg_schema):
    db_conn.execute("""INSERT INTO data_sources (id, name, agency, usage_terms, url) VALUES
                       ('TEST-DONG', '합성 행정동', '테스트', '테스트 전용', 'https://example.org/dong')""")
    with TestClient(create_app(make_settings(database_url=pg_schema[1])), headers={"Origin": ALLOWED_ORIGIN}) as client:
        yield client


SESSION_CONDITIONS = {"workLocation": "합성역", "householdType": "single", "housingType": "monthly",
                      "budget": {"depositMax": 1000, "monthlyRentMax": 60}, "facilities": ["cafe"]}


def test_recommend_without_admin_dongs_is_data_unavailable(api):
    res = api.post("/api/neighborhoods/recommend", json=SESSION_CONDITIONS)
    assert res.status_code == 503 and res.json()["code"] == "DATA_UNAVAILABLE"


def test_recommend_api_shape_matches_frontend_contract(api):
    rent = full_rent([(800, 50, 10), (1300, 70, 10), (900, 55, 10), (700, 40, 10), (1000, 60, 10)])
    api.app.state.neighborhood_sources = lambda conn: sources(rent, FakeStations({d.code: 300 + 100 * i for i, d in enumerate(DONGS)}),
                                                              FakeFacilities({"cafe": (6, 80)}))
    body = api.post("/api/neighborhoods/recommend", json=SESSION_CONDITIONS).json()
    items = body["neighborhoods"]
    assert len(items) == 3 and [n["rank"] for n in items] == [1, 2, 3] and len({n["id"] for n in items}) == 3
    for n in items:
        assert n["reason"] and n["center"]["lat"] and n["sources"] and all(s["url"].startswith("https://") for s in n["sources"])
        assert n["station"]["center"] and n["facilityCounts"] == {"cafe": 6} and n["facilities"][0]["code"] == "cafe"
        assert set(n["score"]["components"]) == {"budget", "station", "facilities"}
    assert body["coverage"]["complete"] is True and body["coverage"]["policy"] == "provisional"
    assert "isMock" not in body


def test_recommend_validation(api):
    bad = dict(SESSION_CONDITIONS, budget={"depositMax": 1000, "monthlyRentMax": 0})
    assert api.post("/api/neighborhoods/recommend", json=bad).json()["code"] == "INVALID_INPUT"


def test_compare_api_uses_session_facilities_and_404(api):
    api.app.state.neighborhood_sources = lambda conn: sources(full_rent([(800, 50, 10)] * 5), FakeStations(), FakeFacilities({"cafe": (2, 400)}))
    body = api.post("/api/neighborhoods/compare", json={"ids": [DONGS[0].code, DONGS[1].code]}).json()
    assert body["coverage"]["facilitiesFromSession"] is False and all(n["facilityCounts"] is None for n in body["neighborhoods"])
    assert api.post("/api/session").status_code == 204
    assert api.put("/api/session/conditions", json=SESSION_CONDITIONS).status_code == 204
    body = api.post("/api/neighborhoods/compare", json={"ids": [DONGS[0].code, DONGS[1].code]}).json()
    assert body["coverage"]["facilitiesFromSession"] is True and body["neighborhoods"][0]["facilityCounts"] == {"cafe": 2}
    assert [n["id"] for n in body["neighborhoods"]] == [DONGS[0].code, DONGS[1].code]
    assert api.post("/api/neighborhoods/compare", json={"ids": ["2600000099", DONGS[0].code]}).json()["code"] == "NOT_FOUND"
    for ids in ([DONGS[0].code], [DONGS[0].code] * 2, ["a", "b", "c", "d"], ["x y", "z"]):
        assert api.post("/api/neighborhoods/compare", json={"ids": ids}).json()["code"] == "INVALID_INPUT"


# ── 직장·학교 위치(FR-006·007, 2026-11-29) ──
def test_workplace_distance_is_scored_for_every_dong_and_named_as_straight_line():
    rent = full_rent([(800, 50, 10)] * 5)
    work = nb.Place("합성역", at(east_m=12000))  # 합성4동(동쪽 12km) 바로 옆
    src = sources(rent, FakeStations({d.code: 300 for d in DONGS}), FakeFacilities({"cafe": (5, 100)}))
    src.locator = lambda text: work
    result = nb.recommend(conditions(), src)
    top = result["items"]
    # 3km 이내(합성3·4동)는 만점, 합성2동은 6km → 0.75점. 합성0동(12km)은 상위 3곳에 들지 않는다.
    assert {i.dong.code for i in top} == {DONGS[2].code, DONGS[3].code, DONGS[4].code} and "workplace" in result["componentsUsed"]
    assert all(i.workplace is not None for i in top) and result["complete"] is True
    four = next(i for i in top if i.dong.code == DONGS[4].code)
    text = nb.reason(four, [])
    assert "합성역까지 직선 " in text and "통근" not in text
    assert nb.item_json(four, [], 1)["workplace"] == {"label": "합성역", "distanceM": 0}


def test_unresolved_workplace_is_a_partial_recommendation_not_zero():
    rent = full_rent([(800, 50, 10)] * 5)
    src = sources(rent, FakeStations({d.code: 300 for d in DONGS}), FakeFacilities({"cafe": (5, 100)}))
    src.locator = lambda text: None
    result = nb.recommend(conditions(), src)
    assert "WORKPLACE_NOT_FOUND" in result["missing"] and result["complete"] is False
    assert all("workplace" not in i.components for i in result["items"])  # 0점으로 넣지 않는다

    def unavailable(text):
        raise nb.Missing("WORKPLACE_GEOCODER_UNAVAILABLE")
    src.locator = unavailable
    assert "WORKPLACE_GEOCODER_UNAVAILABLE" in nb.recommend(conditions(), src)["missing"]


def test_recommend_api_reports_workplace_notes(api):
    rent = full_rent([(800, 50, 10)] * 5)

    def make(conn):
        src = sources(rent, FakeStations({d.code: 300 for d in DONGS}), FakeFacilities({"cafe": (6, 80)}))
        src.locator = lambda text: nb.Place("합성역", at(east_m=6000))
        return src
    api.app.state.neighborhood_sources = make
    body = api.post("/api/neighborhoods/recommend", json=SESSION_CONDITIONS).json()
    assert nb.WORKPLACE_DISTANCE_NOTE in body["coverage"]["notes"] and nb.WORKPLACE_NOTE not in body["coverage"]["notes"]
    assert body["neighborhoods"][0]["workplace"]["label"] == "합성역"


DONG_SQL = "INSERT INTO admin_dongs (code, district_code, name, lat, lng, source_id, location_source_id, location_base_date, location_method, sgis_code)"
DONG_ROW = "('2635099000', '26350', '합성1동', 35.16, 129.16, 'TEST-DONG', 'TEST-DONG', '2026-01-01', 'sgis_boundary_interior_point', '21099000')"


def test_db_locator_uses_verified_station_and_dong_names(db_conn):
    db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, coord_status, coord_match, coord_source_id) VALUES
                       ('S1', '합성역', '1호선', 35.17, 129.07, 'DATA-03', 'verified', 'same_source', 'DATA-03')""")
    db_conn.execute("""INSERT INTO data_sources (id, name, agency, usage_terms) VALUES ('TEST-DONG', '합성', '테스트', '테스트')""")
    db_conn.execute(DONG_SQL + " VALUES " + DONG_ROW)
    from app.map_service import MapService
    locate = nb.db_locator(db_conn, MapService.from_settings(make_settings()))
    assert locate("합성역").label == "합성역" and locate("해운대구 합성1동").center.lat == 35.16
    with pytest.raises(nb.Missing):  # 검증 자료에 없고 카카오 주소 변환도 꺼져 있다
        locate("어딘가 모르는 곳 123")


def test_location_suggest_returns_resolvable_names(db_conn, pg_schema):
    db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, coord_status, coord_match, coord_source_id) VALUES
                       ('S1', '합성역', '1호선', 35.17, 129.07, 'DATA-03', 'verified', 'same_source', 'DATA-03'),
                       ('S2', '합성역', '2호선', 35.1702, 129.07, 'DATA-03', 'verified', 'same_source', 'DATA-03')""")
    db_conn.execute("""INSERT INTO data_sources (id, name, agency, usage_terms) VALUES ('TEST-DONG', '합성', '테스트', '테스트')""")
    db_conn.execute(DONG_SQL + " VALUES " + DONG_ROW + ", ('2635099100', '26350', '합성2동', NULL, NULL, 'TEST-DONG', NULL, NULL, NULL, NULL)")
    with TestClient(create_app(make_settings(database_url=pg_schema[1]))) as client:
        body = client.get("/api/locations/suggest", params={"q": "합성"}).json()
        bad = client.get("/api/locations/suggest", params={"q": "x" * 31})
        percent = client.get("/api/locations/suggest", params={"q": "%"}).json()
    labels = [i["label"] for i in body["items"]]
    assert labels == ["합성역", "해운대구 합성1동"]  # 좌표 없는 동은 내지 않는다(같은 이름 역은 한 번)
    assert body["items"][0]["detail"] == "1호선, 2호선" and bad.status_code == 400 and percent["items"] == []
