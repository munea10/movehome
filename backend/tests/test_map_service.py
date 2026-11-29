"""DATA-06 MapService(카카오 로컬 API) 집중 테스트. 실제 카카오를 부르지 않고 가짜 전송 함수의 합성 응답만 쓴다."""
import json
import logging
import math
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from tests.session_client import SessionTestClient as TestClient
from pydantic import SecretStr

from app import map_service as ms
from app.main import create_app
from tests.conftest import FakeClock, make_settings

KEY = "synthetic-kakao-rest-key-DO-NOT-USE-0123"
CENTER = ms.LatLng(35.1631, 129.1636)  # 합성 기준점(부산 해운대구 부근 좌표)
ROOT = Path(__file__).resolve().parents[2]


def offset(point: ms.LatLng, north_m: float = 0, east_m: float = 0) -> ms.LatLng:
    lat = point.lat + north_m / 111_195.08
    return ms.LatLng(lat, point.lng + east_m / (111_195.08 * math.cos(math.radians(point.lat))))


def place_doc(i: int, point: ms.LatLng, code: str = "CE7", **overrides) -> dict:
    doc = {
        "id": str(1000 + i), "place_name": f"합성장소{i}", "category_name": "합성 > 카페", "category_group_code": code,
        "category_group_name": "카페", "phone": "000-0000-0000", "address_name": f"부산 해운대구 합성동 {i}",
        "road_address_name": f"부산 해운대구 합성로 {i}", "x": f"{point.lng}", "y": f"{point.lat}",
        "place_url": f"http://place.map.kakao.com/{1000 + i}", "distance": "0",
    }
    doc.update(overrides)
    return doc


def body(documents: list, total: int | None = None, is_end: bool = True, pageable: int | None = None) -> dict:
    total = len(documents) if total is None else total
    return {"meta": {"total_count": total, "pageable_count": total if pageable is None else pageable, "is_end": is_end}, "documents": documents}


class FakeTransport:
    """요청 순서대로 응답(상태, 본문)을 돌려준다. 본문이 예외면 던진다."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict, dict, float]] = []

    def __call__(self, url: str, headers: dict, timeout_s: float):
        parts = urllib.parse.urlsplit(url)
        self.calls.append((parts.path, dict(urllib.parse.parse_qsl(parts.query)), headers, timeout_s))
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, BaseException):
            raise item
        status, payload = item
        return status, payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")


def make_client(transport, *, limit=100, ttl=3600, clock=None, retries=1):
    cache = ms.TtlCache(ttl, 100, clock=clock or FakeClock())
    return ms.KakaoLocalClient(SecretStr(KEY), transport=transport, cache=cache, daily_limit=ms.DailyLimit(limit), retries=retries)


def service(*responses, **kw):
    transport = FakeTransport(*responses)
    return ms.MapService(make_client(transport, **kw)), transport


def address_doc(region1="부산", region2="해운대구", x="129.1636", y="35.1631", b_code="2635010500") -> dict:
    return {
        "address_name": f"{region1} {region2} 합성동 1", "address_type": "REGION_ADDR", "x": x, "y": y,
        "address": {"address_name": "합성", "region_1depth_name": region1, "region_2depth_name": region2, "region_3depth_name": "합성동",
                    "b_code": b_code, "h_code": "2635000000", "x": x, "y": y},
        "road_address": None,
    }


# ── 거리 계산 ──
def test_straight_distance_known_values():
    assert ms.straight_distance_m(ms.LatLng(35, 129), ms.LatLng(35, 129)) == 0
    assert ms.straight_distance_m(ms.LatLng(0.0, 124.0), ms.LatLng(1.0, 124.0)) == pytest.approx(111_195.08, abs=0.5)
    north = offset(CENTER, north_m=1500)
    assert ms.straight_distance_m(CENTER, north) == pytest.approx(1500, abs=1)
    east = offset(CENTER, east_m=800)
    assert ms.straight_distance_m(CENTER, east) == pytest.approx(800, abs=1)
    assert ms.straight_distance_m(CENTER, east) == ms.straight_distance_m(east, CENTER)


@pytest.mark.parametrize("meters, text", [(0, "직선 0m"), (4, "직선 0m"), (846, "직선 850m"), (994, "직선 990m"), (995, "직선 1.0km"),
                                          (1249, "직선 1.2km"), (12_345, "직선 12.3km")])
def test_format_distance_labels_straight_line(meters, text):
    assert ms.format_distance(meters) == text


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), True, "100"])
def test_format_distance_rejects_bad(bad):
    with pytest.raises(ValueError):
        ms.format_distance(bad)


# ── 입력 검증 ──
@pytest.mark.parametrize("lat, lng", [(None, 129), (35, None), (float("nan"), 129), (35, float("inf")), (True, 129), ("35", 129),
                                      (32.9, 129), (39.1, 129), (35, 123.9), (35, 132.1), (129, 35)])
def test_invalid_points(lat, lng):
    with pytest.raises(ms.InvalidMapInput):
        ms.valid_point(lat, lng)


@pytest.mark.parametrize("radius", [0, -1, 20_001, 1.5, True, "1000", None])
def test_invalid_radius(radius):
    with pytest.raises(ms.InvalidMapInput):
        ms.valid_radius(radius)


@pytest.mark.parametrize("query", ["", "   ", "가" * 101, "합성\x00로", "합성‮로", 123, None])
def test_invalid_queries(query):
    with pytest.raises(ms.InvalidMapInput):
        ms.clean_query(query)


def test_invalid_inputs_do_not_call_kakao():
    svc, transport = service((200, body([])))
    for call in (lambda: svc.nearby("XX1", CENTER, 1000), lambda: svc.nearby("CE7", CENTER, 0),
                 lambda: svc.nearby("CE7", ms.LatLng(0, 0), 1000), lambda: svc.nearby("CE7", CENTER, 1000, max_results=676),
                 lambda: svc.nearby("CE7", (35.1, 129.1), 1000), lambda: svc.geocode(" ")):
        with pytest.raises(ms.InvalidMapInput):
            call()
    assert transport.calls == []


# ── 주소 → 좌표 ──
def test_geocode_busan_address():
    svc, transport = service((200, body([address_doc()])))
    found = svc.geocode("  부산  해운대구 합성로 1 ")
    assert found == ms.GeocodeResult("부산 해운대구 합성동 1", ms.LatLng(35.1631, 129.1636), "해운대구", "2635010500", 1)
    path, params, headers, timeout = transport.calls[0]
    assert path == ms.ADDRESS_PATH and params == {"query": "부산 해운대구 합성로 1", "page": "1", "size": "10"}
    assert headers["Authorization"] == f"KakaoAK {KEY}" and timeout == 15


def test_geocode_skips_non_busan_and_bad_coordinates():
    docs = [address_doc(region1="경남", region2="양산시"), address_doc(region2="합성구", x="129.0", y="35.1")]
    found = service((200, body(docs)))[0].geocode("합성로")
    assert found.center == ms.LatLng(35.1, 129.0) and found.district is None and found.candidate_count == 1
    # 좌표를 읽을 수 없는 문서가 섞인 응답은 정상 응답이 아니다(4차: 건너뛰지 않고 캐시하지 않는다).
    with pytest.raises(ms.MapError) as err:
        service((200, body([address_doc(x="abc")])))[0].geocode("합성로")
    assert err.value.code == "MAP_BAD_RESPONSE"
    assert service((200, body([address_doc(region1="서울")])))[0].geocode("합성로") is None
    assert service((200, body([])))[0].geocode("없는주소") is None


# ── 카테고리 장소 검색 ──
def test_nearby_sorts_by_straight_distance_and_filters_radius():
    docs = [place_doc(1, offset(CENTER, north_m=900)), place_doc(2, offset(CENTER, east_m=300)),
            place_doc(3, offset(CENTER, north_m=1300)),  # 반경 밖
            place_doc(6, CENTER, code="FD6"),  # 다른 카테고리(위치·ID 불명 문서는 4차부터 응답 전체 오류: test_data05_06_round4)
            place_doc(2, offset(CENTER, east_m=300))]  # 중복 ID
    svc, transport = service((200, body(docs)))
    result = svc.nearby("CE7", CENTER, 1000)
    assert [(p.id, p.distance_m) for p in result.places] == [("1002", 300), ("1001", 900)]
    assert result.distance_kind == "straight_line" and result.count_basis == "kakao_search_results"
    # 중복·형식 불량·다른 분류가 섞이면 전체 결과로 보지 않는다(독립 검증 M1 이전에는 True로 판정했다).
    assert result.complete is False and result.reported_total == 5
    q = result.quality
    assert (q["received"], q["duplicates"], q["skipped_invalid"], q["other_category"], q["outside_radius"]) == (5, 1, 0, 1, 1)
    assert any("직선거리" in n for n in result.notes) and any("실제 전체 시설 수" in n for n in result.notes)
    params = transport.calls[0][1]
    assert params["category_group_code"] == "CE7" and params["radius"] == "1000" and params["sort"] == "distance"
    assert params["size"] == "15" and params["x"].startswith("129.16") and params["y"].startswith("35.16")


def test_nearby_pagination_until_is_end():
    page1 = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15)], total=20, is_end=False)
    page2 = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15, 20)], total=20, is_end=True)
    svc, transport = service((200, page1), (200, page2))
    result = svc.nearby("CE7", CENTER, 2000, max_results=45)
    assert len(result.places) == 20 and result.complete and [c[1]["page"] for c in transport.calls] == ["1", "2"]


def test_nearby_result_limit_marks_incomplete():
    page = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15)], total=300, is_end=False)
    svc, transport = service((200, page))
    result = svc.nearby("CE7", CENTER, 2000, max_results=15)
    assert len(result.places) == 15 and result.complete is False and result.reported_total == 300
    assert len(transport.calls) == 1 and result.quality["limited"] and any("전체 목록이 아닐 수" in n for n in result.notes)


def test_nearby_pageable_cap_marks_incomplete_even_at_end():
    # 카카오가 마지막 쪽이라고 해도 노출 가능 결과가 전체 건수보다 적으면 전체가 아니다.
    page = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(5)], total=900, is_end=True, pageable=5)
    assert service((200, page))[0].nearby("CE7", CENTER, 2000).complete is False


def test_facility_categories_have_no_fake_codes():
    assert set(ms.FACILITY_CATEGORIES) == {"subway-area", "mart", "convenience-store", "park", "hospital", "library", "gym", "cafe"}
    assert all(code is None or code in ms.CATEGORY_CODES for code in ms.FACILITY_CATEGORIES.values())
    assert [k for k, v in ms.FACILITY_CATEGORIES.items() if v is None] == ["park", "library", "gym"]


# ── 오류·재시도·쿼터 ──
@pytest.mark.parametrize("response, code", [
    ((401, {"code": -401, "msg": "synthetic"}), "MAP_AUTH_FAILED"),
    ((403, {"code": -3, "msg": "synthetic"}), "MAP_NOT_ENABLED"),
    ((400, {"code": -10, "msg": "API limit has been exceeded."}), "MAP_QUOTA_EXCEEDED"),
    ((400, {"code": -11, "msg": "synthetic"}), "MAP_QUOTA_EXCEEDED"),
    ((400, {"errorType": "x", "message": "API limit has been exceeded."}), "MAP_QUOTA_EXCEEDED"),
    ((429, b""), "MAP_QUOTA_EXCEEDED"),
    ((400, {"code": -2, "msg": "synthetic"}), "MAP_BAD_REQUEST"),
    ((200, {"documents": []}), "MAP_BAD_RESPONSE"),
    ((200, b"<html>"), "MAP_BAD_RESPONSE"),
    ((200, {"meta": {}, "documents": {}}), "MAP_BAD_RESPONSE"),
    ((200, {"meta": {}, "documents": ["x"]}), "MAP_BAD_RESPONSE"),
])
def test_error_responses_are_not_retried(response, code):
    svc, transport = service(response)
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 1000)
    assert err.value.code == code and len(transport.calls) == 1 and not err.value.retryable


@pytest.mark.parametrize("failure, code", [
    (TimeoutError(), "MAP_TIMEOUT"), (OSError("synthetic"), "MAP_UNAVAILABLE"), ((503, b""), "MAP_UNAVAILABLE"),
    ((500, {"code": -1}), "MAP_UNAVAILABLE"),
])
def test_timeout_and_server_errors_retry_once(failure, code):
    svc, transport = service(failure, failure)
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 1000)
    assert err.value.code == code and err.value.retryable and len(transport.calls) == 2


def test_retry_then_success():
    svc, transport = service(TimeoutError(), (200, body([place_doc(1, CENTER)])))
    assert len(svc.nearby("CE7", CENTER, 100).places) == 1 and len(transport.calls) == 2


def test_daily_limit_blocks_before_sending_and_counts_retries():
    svc, transport = service(TimeoutError(), (200, body([])), limit=2)
    svc.nearby("CE7", CENTER, 100)  # 시간 초과 1 + 재시도 1 = 2건
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 200)
    assert err.value.code == "MAP_LOCAL_LIMIT" and len(transport.calls) == 2


def test_daily_limit_resets_on_new_kst_day():
    now = [datetime(2026, 11, 28, 23, 59, tzinfo=ms.KST)]
    limit = ms.DailyLimit(1, now=lambda: now[0])
    limit.acquire()
    with pytest.raises(ms.MapError):
        limit.acquire()
    now[0] += timedelta(minutes=2)
    limit.acquire()
    assert limit.used == 1
    with pytest.raises(ms.MapError):
        ms.DailyLimit(0).acquire()


# ── 캐시 ──
def test_same_request_is_cached_until_ttl_then_refetched():
    clock = FakeClock()
    svc, transport = service((200, body([place_doc(1, CENTER)])), clock=clock, ttl=86_400)
    svc.nearby("CE7", CENTER, 100)
    svc.nearby("CE7", CENTER, 100)
    assert len(transport.calls) == 1
    svc.nearby("CE7", CENTER, 150)  # 다른 요청은 따로
    assert len(transport.calls) == 2
    clock.advance(86_400)  # 24시간이 지나면 만료
    svc.nearby("CE7", CENTER, 100)
    assert len(transport.calls) == 3


def test_failures_are_not_cached():
    svc, transport = service((400, {"code": -2}), (200, body([])))
    with pytest.raises(ms.MapError):
        svc.nearby("CE7", CENTER, 100)
    svc.nearby("CE7", CENTER, 100)
    assert len(transport.calls) == 2


def test_cache_bounds_and_disable():
    clock = FakeClock()
    cache = ms.TtlCache(10, 2, clock=clock)
    for i in range(3):
        cache.put((i,), {"v": i})
    assert len(cache) == 2 and cache.get((0,)) is None and cache.get((2,)) == {"v": 2}
    clock.advance(10)
    assert len(cache) == 0
    off = ms.TtlCache(0, 10)
    off.put((1,), {})
    assert off.get((1,)) is None and not off.enabled


def test_settings_cap_cache_at_24_hours():
    with pytest.raises(ValueError):
        make_settings(kakao_cache_ttl_s=86_401)
    with pytest.raises(ValueError):
        make_settings(kakao_timeout_s=16)


# ── 키 노출 방지·대체 처리 ──
def test_key_never_in_errors_logs_or_repr(caplog):
    svc, transport = service(OSError(f"synthetic {KEY}"), (401, {"msg": KEY}))
    with caplog.at_level(logging.DEBUG), pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 100)
    text = caplog.text + str(err.value) + repr(err.value.__context__) + repr(err.value.__cause__) + repr(svc._client)
    assert KEY not in text and "부산" not in caplog.text


def test_query_not_logged(caplog):
    svc, _ = service((500, b""))
    with caplog.at_level(logging.DEBUG), pytest.raises(ms.MapError):
        svc.geocode("부산 합성구 비밀로 77")
    assert "비밀로" not in caplog.text


@pytest.mark.parametrize("overrides, code", [
    ({}, "MAP_DISABLED"),
    ({"kakao_local_enabled": True}, "MAP_NOT_CONFIGURED"),
    ({"kakao_local_enabled": True, "kakao_rest_api_key": "a b"}, "MAP_NOT_CONFIGURED"),
])
def test_service_unavailable_without_opt_in_or_key(overrides, code):
    calls = []
    svc = ms.MapService.from_settings(make_settings(**overrides), transport=lambda *a: calls.append(a))
    assert not svc.available
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 100)
    assert err.value.code == code and calls == []


def test_enabled_service_uses_settings():
    transport = FakeTransport((200, body([])))
    svc = ms.MapService.from_settings(make_settings(kakao_local_enabled=True, kakao_rest_api_key=KEY, kakao_daily_call_limit=1), transport=transport)
    svc.nearby("CE7", CENTER, 100)
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", CENTER, 101)
    assert err.value.code == "MAP_LOCAL_LIMIT" and len(transport.calls) == 1


def test_settings_service_caches_same_request():
    # 회귀: 빈 TtlCache가 거짓으로 평가돼 캐시가 꺼지던 결함
    transport = FakeTransport((200, body([])))
    svc = ms.MapService.from_settings(make_settings(kakao_local_enabled=True, kakao_rest_api_key=KEY), transport=transport)
    for _ in range(3):
        svc.nearby("CE7", CENTER, 100)
    assert len(transport.calls) == 1
    no_cache = FakeTransport((200, body([])))
    svc = ms.MapService.from_settings(make_settings(kakao_local_enabled=True, kakao_rest_api_key=KEY, kakao_cache_ttl_s=0), transport=no_cache)
    svc.nearby("CE7", CENTER, 100)
    svc.nearby("CE7", CENTER, 100)
    assert len(no_cache.calls) == 2


def test_app_starts_and_other_apis_work_without_kakao(store):
    app = create_app(make_settings(kakao_local_enabled=True, kakao_rest_api_key=None), sessions=store)
    with TestClient(app) as client:
        assert client.get("/api/health/live").status_code == 200
        assert client.get("/api/session/conditions").status_code == 200
        # 학교 조회는 구현됐다: 잘못된 본문은 400, DB 없이 정상 본문은 503(앱 전체는 계속 동작)
        assert client.post("/api/schools/search", json={}).json()["code"] == "INVALID_INPUT"
        assert client.post("/api/schools/search", json={"query": "합성역", "radiusM": 2000}).status_code == 503
    assert not app.state.map_service.available


def test_rest_key_not_exposed_to_frontend():
    env_example = (ROOT / "frontend" / ".env.example").read_text(encoding="utf-8")
    assert "KAKAO_REST" not in env_example
    offenders = [p for p in (ROOT / "frontend" / "src").rglob("*.ts*") if "KAKAO_REST" in p.read_text(encoding="utf-8")
                 or "dapi.kakao.com/v2/local" in p.read_text(encoding="utf-8")]
    assert offenders == []
    backend_example = (ROOT / "backend" / ".env.example").read_text(encoding="utf-8")
    assert "KAKAO_REST_API_KEY=\n" in backend_example and "KAKAO_LOCAL_ENABLED=false" in backend_example


# ── 키워드 검색(공원·도서관·체육시설). 분류명은 2026-11-28 실제 응답에서 확인한 값을 합성 문서에 쓴다. ──
@pytest.mark.parametrize("facility, query, accepted, rejected", [
    ("park", "공원", ["여행 > 공원 > 도시근린공원", "여행 > 공원"], ["교통,수송 > 교통시설 > 주차장", "서비스,산업 > 보관,저장 > 물품보관소 > 무인보관함"]),
    ("library", "도서관", ["교육,학문 > 학습시설 > 도서관 > 작은도서관", "교육,학문 > 학습시설 > 도서관"], ["가정,생활 > 유아 > 장난감,완구 > 장난감대여"]),
    ("gym", "체육시설", ["스포츠,레저 > 스포츠시설 > 헬스클럽", "스포츠,레저 > 스포츠시설", "스포츠,레저 > 스포츠시설 > 스포츠센터"], ["음식점 > 카페"]),
])
def test_keyword_search_filters_by_real_category_names(facility, query, accepted, rejected):
    docs = [place_doc(i, offset(CENTER, east_m=10 * i), code="", category_name=c) for i, c in enumerate(accepted + rejected)]
    svc, transport = service((200, body(docs)))
    result = svc.nearby_keyword(facility, CENTER, 1000)
    assert [p.category_name for p in result.places] == accepted
    assert result.quality["other_category"] == len(rejected)
    assert result.complete is False and result.count_basis == "kakao_keyword_results" and result.keyword == query
    params = transport.calls[0][1]
    assert transport.calls[0][0] == ms.KEYWORD_PATH and params["query"] == query and params["radius"] == "1000" and params["sort"] == "distance"


def test_keyword_search_rejects_unknown_facility_without_call():
    svc, transport = service((200, body([])))
    with pytest.raises(ms.InvalidMapInput):
        svc.nearby_keyword("cafe", CENTER, 1000)
    assert transport.calls == []


def test_pageable_short_marks_category_incomplete():
    # 실제 응답: 반경 500m 카페 total_count 89, pageable_count 45
    docs = [place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15)]
    result = service((200, body(docs, total=89, is_end=False, pageable=45)))[0].nearby("CE7", CENTER, 500, max_results=15)
    assert result.complete is False and result.quality["pageable_short"] and result.quality["limited"] and result.reported_total == 89


def test_meta_change_between_pages_marks_incomplete():
    p1 = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15)], total=20, is_end=False)
    p2 = body([place_doc(i, offset(CENTER, east_m=10 * i)) for i in range(15, 21)], total=21, is_end=True)
    result = service((200, p1), (200, p2))[0].nearby("CE7", CENTER, 2000)
    assert result.complete is False and result.quality["meta_changed"]


@pytest.mark.parametrize("meta", [{"total_count": "1", "pageable_count": 1, "is_end": True}, {"total_count": 1, "pageable_count": 1},
                                  {"total_count": 1, "pageable_count": -1, "is_end": True}, {"total_count": True, "pageable_count": 1, "is_end": True}])
def test_bad_meta_is_not_cached(meta):
    svc, transport = service((200, {"meta": meta, "documents": []}), (200, body([])))
    with pytest.raises(ms.MapError):
        svc.nearby("CE7", CENTER, 100)
    svc.nearby("CE7", CENTER, 100)
    assert len(transport.calls) == 2
