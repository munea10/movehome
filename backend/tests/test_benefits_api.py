"""혜택 목록·상세(FR-010·011)와 데이터 출처(FR-017) API. 실제 PostgreSQL 임시 스키마에 합성 데이터를 수집기로 적재해 확인한다."""
import json
import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from tests.session_client import SessionTestClient as TestClient
from pydantic import SecretStr

from app.benefit_notes import apply_end_date, closed_on
from app.collectors import CollectError
from app.collectors.benefits import collect
from app.collectors.odcloud import OdcloudClient
from app.main import create_app
from app.routes import benefits as benefit_routes
from app.routes.benefits import AGE_UNKNOWN_MARK, AGE_UNKNOWN_NOTE, FINAL_CHECK, UNKNOWN, _short
from tests.conftest import ALLOWED_ORIGIN, make_settings
from tests.fake_odcloud import KEY, LIST, FakeOdcloud, item, status

QUERY = {"district": "해운대구", "ageGroup": "19-34", "householdType": "single"}


@pytest.fixture
def api(db_conn, pg_schema):
    with TestClient(create_app(make_settings(database_url=pg_schema[1]))) as client:
        yield client


@pytest.fixture
def load(db_conn):
    fake = FakeOdcloud()

    def run(items, conditions=(), details=()):
        fake.fill(items, details, conditions)
        return collect(db_conn, OdcloudClient(SecretStr(KEY), base_url=fake.url, retries=0))

    run.fake = fake
    yield run
    fake.close()


def ids(response):
    assert response.status_code == 200, response.text
    return [i["id"] for i in response.json()["items"]]


def search(api, **changes):
    return api.post("/api/benefits", json=QUERY | changes)


def test_not_collected_yet_is_reported_honestly(api):
    for r in (search(api), api.get("/api/benefits/any-id")):
        assert r.status_code == 503
        assert r.json()["code"] == "SERVICE_UNAVAILABLE" and r.json()["retryable"] is True


def test_list_shape_matches_contract(api, load):
    load([item("c1"), item("h1", "부산광역시 해운대구", 지원내용="가" * 500)])
    body = search(api).json()
    assert set(body) == {"items", "isCityWideFallback"} and body["isCityWideFallback"] is False
    district, city = body["items"]
    assert set(city) == {"id", "title", "agency", "level", "target", "summary", "applyMethod", "url", "baseDate"}
    assert (district["id"], district["level"], district["agency"]) == ("h1", "district", "부산광역시 해운대구")
    assert city == {
        "id": "c1", "title": "합성 서비스 c1", "agency": "부산광역시", "level": "city", "target": "합성 대상 c1", "summary": "합성 내용 c1",
        "applyMethod": "방문 신청 / 온라인 신청", "url": "https://www.example.org/svc/c1", "baseDate": "2026-11-01",
    }
    assert district["summary"] == "가" * 200 + " …"
    assert api.get("/api/benefits/h1").json()["content"] == "가" * 500 + "\n\n[구비서류]\n해당없음"  # 전체 문구는 상세에 있다.


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("월 20만원", "월 20만원"), ("", UNKNOWN), (" \n ", UNKNOWN), ("가" * 200, "가" * 200),
        ("나 " * 98 + "월 200만원 지원", "나 " * 98 + "월 …"),  # 금액 중간에서 자르지 않는다.
        ("나 " * 97 + "월 200 만원 지원", "나 " * 97 + "월 …"),
        ("가" * 195 + "1,000,000원", "가" * 195 + " …"),
        ("1" * 300, "자세한 내용은 상세 정보에서 확인해 주세요."),
    ],
)
def test_list_text_is_never_cut_inside_an_amount(text, expected):
    assert _short(text) == expected


def test_filters_by_district_age_and_household(api, load):
    load(
        [
            item("city"), item("hd", "부산광역시 해운대구"), item("sy", "부산광역시 수영구"), item("youth"), item("senior"), item("single"),
            item("family"), item("unknown"), item("anyhome"), item("baby"),
        ],
        conditions=[
            {"서비스ID": "youth", "JA0110": 19, "JA0111": 39}, {"서비스ID": "senior", "JA0110": 65}, {"서비스ID": "single", "JA0110": 0, "JA0111": 120, "JA0404": "Y"},
            {"서비스ID": "family", "JA0110": 0, "JA0111": 120, "JA0411": "Y"}, {"서비스ID": "unknown", "JA0110": None, "JA0404": ""},
            {"서비스ID": "anyhome", "JA0404": "Y", "JA0410": "Y"}, {"서비스ID": "baby", "JA0110": 0, "JA0111": 2},
        ],
    )
    always = {"city", "unknown", "anyhome"}  # 제한 없음·미확인은 제외하지 않는다.
    assert set(ids(search(api))) == always | {"hd", "youth", "single"}
    assert set(ids(search(api, district="수영구"))) == always | {"sy", "youth", "single"}
    assert set(ids(search(api, ageGroup="65-plus"))) == always | {"hd", "senior", "single"}
    assert set(ids(search(api, ageGroup="50-64", householdType="couple"))) == always | {"hd"}
    # 자녀 동반 가구에는 자녀 나이가 대상인 혜택도 후보로 보여 준다.
    assert set(ids(search(api, householdType="with-children"))) == always | {"hd", "youth", "family", "baby"}
    # 구·군 → 조건이 특정된 혜택 순서
    assert ids(search(api))[:2] == ["hd", "single"]


def test_city_fallback_only_when_no_district_match(api, load):
    load([item("city"), item("hd", "부산광역시 해운대구"), item("sy", "부산광역시 수영구")], conditions=[{"서비스ID": "sy", "JA0110": 65}])
    r = search(api, district="수영구").json()
    assert r["isCityWideFallback"] is True and [i["level"] for i in r["items"]] == ["city"]
    assert search(api).json()["isCityWideFallback"] is False


def test_no_match_returns_empty_without_fallback(api, load):
    load([item("senior")], conditions=[{"서비스ID": "senior", "JA0110": 65, "JA0410": "Y"}])
    assert search(api).json() == {"items": [], "isCityWideFallback": False}


def test_services_only_for_organizations_are_excluded(api, load):
    # 실제 자료에서 확인한 값과 복합 구분(||)
    individual = ["개인", "가구", "개인||가구", "개인||법인/시설/단체", "개인||소상공인", "개인||가구||소상공인", "가구||법인/시설/단체", "가구||소상공인"]
    organization = ["소상공인", "법인/시설/단체", "소상공인||법인/시설/단체"]
    load(
        [item(f"i{n}", 사용자구분=v) for n, v in enumerate(individual)] + [item(f"o{n}", 사용자구분=v) for n, v in enumerate(organization)]
        + [item("none", 사용자구분=None), item("new", 사용자구분="처음 보는 값")]
        + [item("resident", 사용자구분="소상공인", 지원대상="주민등록지가 합성구인 청년사업자"), item("worksite", 사용자구분="법인/시설/단체", 지원대상="본점 소재지가 부산인 사업장")]
    )
    assert set(ids(search(api))) == {f"i{n}" for n in range(len(individual))} | {"none", "new", "resident"}
    assert api.get("/api/benefits/o0").status_code == 200  # 자료는 지우지 않으며 상세는 볼 수 있다.


def test_benefits_open_to_every_age_are_not_ranked_as_specific(api, load):
    load([item("a-all"), item("b-youth")], conditions=[{"서비스ID": "a-all", "JA0110": 0, "JA0111": 120, "JA0410": "Y"}, {"서비스ID": "b-youth", "JA0110": 19, "JA0111": 39, "JA0410": "Y"}])
    assert ids(search(api)) == ["b-youth", "a-all"]


def test_unknown_age_is_marked_and_listed_after_confirmed(api, load):
    load(
        [item("a-unknown", 지원대상="만 75세 이상 어르신"), item("b-all"), item("c-youth")],
        conditions=[{"서비스ID": "a-unknown", "JA0410": "Y"}, {"서비스ID": "c-youth", "JA0110": 19, "JA0111": 39, "JA0410": "Y"}],
    )
    items = search(api).json()["items"]
    assert [i["id"] for i in items] == ["c-youth", "b-all", "a-unknown"]
    assert items[2]["target"] == f"{AGE_UNKNOWN_MARK}만 75세 이상 어르신"  # 나이를 추정해 빼지 않고 확인이 필요하다고 알린다.
    assert not any(i["target"].startswith("※") for i in items[:2])
    detail = api.get("/api/benefits/a-unknown").json()
    assert detail["target"] == "만 75세 이상 어르신" and AGE_UNKNOWN_NOTE in detail["notice"]  # 상세 원문은 그대로다.
    assert AGE_UNKNOWN_NOTE not in api.get("/api/benefits/b-all").json()["notice"]


def test_closed_period_is_marked_but_kept(api, load, db_conn, monkeypatch):
    monkeypatch.setattr(benefit_routes, "_today", lambda: date(2026, 11, 26))
    load([item("a-closed", 신청기한="2026.04.20~2026.05.10"), item("b-open", 신청기한="2026.03.03~2026.11.30"), item("c-today", 신청기한="2026.11.1.~11.26."), item("d-always")])
    items = search(api).json()["items"]
    assert [i["id"] for i in items] == ["b-open", "c-today", "d-always", "a-closed"]
    assert items[3]["applyMethod"] == "※ 접수 기간 지남(2026-05-10까지) · 방문 신청 / 온라인 신청"
    assert not any("※" in i["applyMethod"] for i in items[:3])
    detail = api.get("/api/benefits/a-closed").json()
    assert detail["applyPeriod"] == "2026.04.20~2026.05.10" and detail["applyMethod"] == "방문 신청\n온라인 신청"
    assert "접수 기간 지남" in detail["notice"] and "폐지" not in detail["notice"]
    assert "접수 기간 지남" not in api.get("/api/benefits/c-today").json()["notice"]
    assert db_conn.execute("SELECT count(*) AS n FROM benefits WHERE withdrawn_at IS NULL").fetchone()["n"] == 4


def test_today_is_the_korean_date(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc).astimezone(tz)  # 한국은 26일 0시
    monkeypatch.setattr(benefit_routes, "datetime", Clock)
    assert benefit_routes._today() == date(2026, 11, 26)


@pytest.mark.parametrize(
    ("period", "end"),
    [
        # 실제 자료의 형식
        ("2025.02.03~2025.02.28", "2025-02-28"), ("2025.2.19.~2025.2.27.", "2025-02-27"), ("2026. 1. 7.(수) ~ 1. 14.(수)", "2026-01-14"),
        ("2026. 8. 10.(월) 09시~8.21.(금) 18시", "2026-08-21"), ("2026.04.06.(월) 10:00~04.24.(금) 18:00", "2026-04-24"),
        ("2026.  3.  3. 09:00 ~ 2026. 11. 30. 23:59", "2026-11-30"), ("20260201~20261215", "2026-12-15"), (" 2026-01-01 ~ 2026-01-01 ", "2026-01-01"),
        # 명확하지 않으면 판단하지 않는다.
        ("상시신청", None), ("", None), (None, None), ("2026.01.15.~2025.12.15.", None), ("'26. 3. 3. ~ 12. 13.", None), ("2025-03.", None),
        ("2026.12.1.~2.28.", None), ("2026.02.30~2026.03.40", None), ("2026.1.1.~2026.2.28. 예산 소진 시 종료", None), ("3월~8월 신청 가능", None),
        ("2026.4.~ 12.  매월 1~10일 신청 ※ 선착순 접수로 예산 소진 시 조기 마감", None), ("2026년 2월 ~12월", None), ("1차 2026.1.1~2026.2.1", None),
        ("2026.1.1~2026.2.1, 2026.9.1~2026.10.1", None), ("부산 관할 위탁의료기관에서 2026. 10. 19.(월)~2027. 4. 30.(금)까지 접종 가능", None),
        ("매년 1~2월경", None), ("출생일로부터 60일 이내", None), ("3.3.~11.30.", None), ("접수기관 별 상이", None),
    ],
)
def test_only_clear_periods_have_an_end_date(period, end):
    assert apply_end_date(period) == (date.fromisoformat(end) if end else None)
    if end:
        assert closed_on(period, date.fromisoformat(end)) is None and closed_on(period, date.fromisoformat(end) + timedelta(days=1)) is not None


def test_withdrawn_benefit_is_hidden(api, load):
    load([item("a"), item("b")])
    load([item("a")])
    assert ids(search(api)) == ["a"]
    assert api.get("/api/benefits/b").status_code == 404


def test_detail_shape_notice_and_source(api, load, db_conn):
    result = load([item("a", 선정기준="합성 기준")])
    body = api.get("/api/benefits/a").json()
    assert set(body) == {
        "id", "title", "agency", "level", "target", "summary", "applyMethod", "url", "baseDate", "content", "contact", "applyPeriod", "notice",
    }
    assert body["content"] == "합성 내용 a\n\n[선정기준]\n합성 기준\n\n[구비서류]\n해당없음" and body["contact"] == "합성과/000-000-0000" and body["applyPeriod"] == "상시신청"
    assert body["notice"].startswith(FINAL_CHECK)
    assert "행정안전부 대한민국 공공서비스(혜택) 정보" in body["notice"] and f"수집일 {result.job['base_date']}" in body["notice"]


def test_missing_values_are_marked_not_invented(api, load):
    bare = {k: v if k in ("서비스ID", "서비스명", "소관기관명", "상세조회URL") else None for k, v in item("bare").items()}
    load([bare, item("x"), item("y")], details=[{"서비스ID": "bare", "구비서류": None}])
    [listed] = [i for i in search(api).json()["items"] if i["id"] == "bare"]
    detail = api.get("/api/benefits/bare").json()
    for body in (listed, detail):
        assert body["target"] == body["summary"] == body["applyMethod"] == UNKNOWN and body["baseDate"] is None
    assert detail["content"] == UNKNOWN and detail["contact"] is None and detail["applyPeriod"] is None


@pytest.mark.parametrize("benefit_id", ["없는혜택", "nope", "a%27%20OR%201%3D1", "x" * 101, "mock-b1"])
def test_unknown_detail_is_404(api, load, benefit_id):
    load([item("a")])
    r = api.get(f"/api/benefits/{benefit_id}")
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [
        {}, {"district": "해운대구"}, QUERY | {"district": "강남구"}, QUERY | {"ageGroup": "20"}, QUERY | {"householdType": "x"},
        QUERY | {"district": None}, QUERY | {"district": ["해운대구"]}, QUERY | {"extra": 1}, QUERY | {"district": "중구' OR '1'='1"}, [],
    ],
)
def test_invalid_query_is_rejected_without_echo(api, load, body):
    load([item("a")])
    r = api.post("/api/benefits", json=body)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_INPUT"
    assert "강남구" not in r.text and "OR '1'" not in r.text


def test_conditions_are_not_logged_and_response_is_not_cached(api, load, caplog):
    load([item("a")])
    caplog.set_level(logging.DEBUG)
    r = search(api)
    assert r.headers["cache-control"] == "no-store"
    assert not any(value in caplog.text for value in ("해운대구", "19-34", "single"))


def test_foreign_origin_is_rejected(api):
    assert api.post("/api/benefits", json=QUERY, headers={"Origin": "https://evil.example"}).status_code == 403
    assert api.post("/api/benefits", json=QUERY, headers={"Origin": ALLOWED_ORIGIN}).status_code == 503


def test_database_down_is_503():
    settings = make_settings(database_url="postgresql://movehome:synthetic-secret@127.0.0.1:1/movehome", db_connect_timeout_s=1)
    with TestClient(create_app(settings)) as client:
        for r in (search(client), client.get("/api/benefits/a"), client.get("/api/data-sources")):
            assert r.status_code == 503 and r.json()["code"] == "SERVICE_UNAVAILABLE" and "synthetic-secret" not in r.text
    with TestClient(create_app(make_settings())) as client:
        assert search(client).status_code == 503


def test_saved_session_conditions_can_be_used_for_search(api, load):
    """생활 조건 저장 → 같은 값으로 혜택 조회(화면의 자동 채우기와 같은 흐름). 조회는 저장된 조건을 바꾸지 않는다."""
    load([item("hd", "부산광역시 해운대구")])
    conditions = {
        "workLocation": "합성역", "householdType": "single", "housingType": "jeonse", "budget": {"depositMax": 10000, "monthlyRentMax": None},
        "facilities": ["park"], "ageGroup": "19-34", "district": "해운대구",
    }
    assert api.post("/api/session").status_code == 204
    assert api.put("/api/session/conditions", json=conditions).status_code == 204
    saved = api.get("/api/session/conditions").json()["conditions"]
    assert ids(api.post("/api/benefits", json={k: saved[k] for k in QUERY})) == ["hd"]
    assert api.get("/api/session/conditions").json()["conditions"] == saved


def test_data_sources_show_only_real_collection_state(api, load, db_conn):
    before = {s["id"]: s for s in api.get("/api/data-sources").json()["items"]}
    # DATA-03-STD(0006), DATA-05-LOC: 학교 좌표 출처(0010), ADM-01·02: 행정동 코드·경계(0012), ADDR-01·DATA-02-CSV(0013), SUPP-01(0004)
    assert list(before) == ["ADDR-01", "ADM-01", "ADM-02", "DATA-01", "DATA-02", "DATA-02-CSV", "DATA-03", "DATA-03-STD", "DATA-04", "DATA-05", "DATA-05-LOC", "DATA-06", "DATA-07", "SUPP-01"]
    for source in before.values():
        assert set(source) == {"id", "name", "agency", "usageTerms", "updateCycle", "baseDate", "url", "status", "statusLabel", "lastCollectedAt", "lastAttemptFailed"}
        assert source["baseDate"] is None and "미수집(등록 예정)" in source["updateCycle"] and source["url"].startswith("https://")

    result = load([item("a")])
    today = result.job["base_date"].isoformat()
    after = {s["id"]: s for s in api.get("/api/data-sources").json()["items"]}
    assert after["DATA-01"]["baseDate"] == today and after["DATA-01"]["updateCycle"] == f"주 1회 수집 · 최근 수집 {today}"
    assert {k: v for k, v in after.items() if k != "DATA-01"} == {k: v for k, v in before.items() if k != "DATA-01"}

    load.fake.fail(LIST, 1, status(500))
    with pytest.raises(CollectError):
        load([item("a")])
    failed = {s["id"]: s for s in api.get("/api/data-sources").json()["items"]}["DATA-01"]
    assert failed["baseDate"] == today and failed["updateCycle"].endswith("최근 수집 시도 실패(이전 자료 유지)")
    assert ids(search(api)) == ["a"]


def test_responses_never_claim_mock(api, load):
    load([item("a")])
    for r in (search(api), api.get("/api/benefits/a"), api.get("/api/data-sources")):
        assert "isMock" not in json.dumps(r.json())
