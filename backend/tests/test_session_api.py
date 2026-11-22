"""생활 조건 서버 세션 API(FR-006, UC-006, NFR-003) 통합 테스트. 합성 데이터만 사용."""
import copy
import logging

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import ALLOWED_ORIGIN, make_settings

URL = "/api/session/conditions"
VALID = {
    "workLocation": "  서면역  ",
    "householdType": "single",
    "housingType": "monthly",
    "budget": {"depositMax": 1000, "monthlyRentMax": 50},
    "facilities": ["park", "subway-area"],
    "ageGroup": "19-34",
    "district": "부산진구",
}
JEONSE = {
    "workLocation": "연산동",
    "householdType": "with-children",
    "housingType": "jeonse",
    "budget": {"depositMax": 20000, "monthlyRentMax": None},
    "facilities": ["library"],
}


def cookie_header(response) -> str:
    return response.headers.get("set-cookie", "")


def test_get_without_session_returns_null_and_sets_no_cookie(client):
    r = client.get(URL)
    assert r.status_code == 200
    assert r.json() == {"conditions": None}
    assert "set-cookie" not in r.headers
    assert r.headers["cache-control"] == "no-store"


def test_put_then_get_returns_normalized_conditions(client, store):
    r = client.put(URL, json=VALID)
    assert r.status_code == 204
    header = cookie_header(r)
    assert header.startswith("mh_sid=")
    assert "HttpOnly" in header and "SameSite=lax" in header and "Path=/api" in header
    assert "Max-Age" not in header and "expires" not in header.lower()  # 세션 쿠키
    assert store.count() == 1

    got = client.get(URL).json()["conditions"]
    assert got["workLocation"] == "서면역"
    assert got["facilities"] == ["subway-area", "park"]  # 정해진 순서로 정리
    assert got["budget"] == {"depositMax": 1000, "monthlyRentMax": 50}
    assert got["district"] == "부산진구" and got["ageGroup"] == "19-34"


def test_optional_fields_are_omitted_and_jeonse_budget(client):
    assert client.put(URL, json=JEONSE).status_code == 204
    got = client.get(URL).json()["conditions"]
    assert "ageGroup" not in got and "district" not in got
    assert got["budget"] == {"depositMax": 20000, "monthlyRentMax": None}


def test_overwrite_keeps_same_session(client, store):
    first = client.put(URL, json=VALID)
    token = first.cookies.get("mh_sid")
    second = client.put(URL, json=JEONSE)
    assert "set-cookie" not in second.headers  # 기존 세션 재사용
    assert client.cookies.get("mh_sid") == token
    assert store.count() == 1
    assert client.get(URL).json()["conditions"]["housingType"] == "jeonse"


def test_sessions_are_isolated(store):
    app = create_app(make_settings(), sessions=store)
    with TestClient(app) as a, TestClient(app) as b:
        assert a.put(URL, json=VALID).status_code == 204
        assert b.get(URL).json() == {"conditions": None}
        assert b.put(URL, json=JEONSE).status_code == 204
        assert a.get(URL).json()["conditions"]["housingType"] == "monthly"
        assert b.get(URL).json()["conditions"]["housingType"] == "jeonse"
        assert a.cookies.get("mh_sid") != b.cookies.get("mh_sid")
        assert store.count() == 2


def test_forged_or_malformed_cookie_is_ignored(client):
    client.put(URL, json=VALID)
    client.cookies.clear()
    client.cookies.set("mh_sid", "A" * 43, path="/api")
    r = client.get(URL)
    assert r.json() == {"conditions": None}
    client.cookies.clear()
    client.cookies.set("mh_sid", "../../etc'--", path="/api")
    assert client.get(URL).json() == {"conditions": None}


def test_idle_expiry_deletes_data_and_reports_session_expired(client, store, clock):
    client.put(URL, json=VALID)
    session_data = store.lookup(client.cookies.get("mh_sid"), touch=False).data
    clock.advance(30 * 60)
    r = client.get(URL)
    assert r.status_code == 401
    assert r.json()["code"] == "SESSION_EXPIRED" and r.json()["retryable"] is False
    assert 'mh_sid=""' in cookie_header(r) or "Max-Age=0" in cookie_header(r)
    assert store.count() == 0
    assert session_data.conditions is None  # 메모리에서도 실제로 지움


def test_activity_extends_session(client, clock):
    client.put(URL, json=VALID)
    for _ in range(3):
        clock.advance(29 * 60)
        assert client.get(URL).status_code == 200
    # 다른 API 요청(세션 쿠키 포함)도 활동으로 센다
    clock.advance(29 * 60)
    client.get("/api/health/live")
    clock.advance(29 * 60)
    assert client.get(URL).json()["conditions"] is not None


def test_put_after_expiry_creates_new_session(client, store, clock):
    client.put(URL, json=VALID)
    old = client.cookies.get("mh_sid")
    clock.advance(31 * 60)
    r = client.put(URL, json=JEONSE)
    assert r.status_code == 204
    assert client.cookies.get("mh_sid") != old
    assert client.get(URL).json()["conditions"]["housingType"] == "jeonse"
    assert store.count() == 1


def test_sweep_removes_expired_sessions(client, store, clock):
    client.put(URL, json=VALID)
    clock.advance(30 * 60)
    assert store.sweep() == 1
    assert store.count() == 0


def test_delete_conditions_keeps_session(client, store):
    client.put(URL, json=VALID)
    r = client.delete(URL)
    assert r.status_code == 204
    assert client.get(URL).json() == {"conditions": None}
    assert store.count() == 1


def test_end_session_deletes_everything_and_cookie(client, store):
    client.put(URL, json=VALID)
    token = client.cookies.get("mh_sid")
    data = store.lookup(token, touch=False).data
    data.add_turn("이전 질문", "이전 답변")
    r = client.delete("/api/session")
    assert r.status_code == 204
    assert "Max-Age=0" in cookie_header(r) or 'mh_sid=""' in cookie_header(r)
    assert store.count() == 0
    assert data.conditions is None and data.recent_turns() == []
    # 명시적으로 종료한 세션 토큰은 만료가 아니라 없음으로 처리
    client.cookies.clear()
    client.cookies.set("mh_sid", token, path="/api")
    assert client.get(URL).json() == {"conditions": None}


def test_delete_endpoints_are_idempotent_without_session(client):
    assert client.delete(URL).status_code == 204
    assert client.delete("/api/session").status_code == 204


INVALID_CASES = {
    "missing field": lambda c: c.pop("housingType"),
    "extra field": lambda c: c.update(phone="010-1234-5678"),
    "bool as amount": lambda c: c["budget"].update(depositMax=True),
    "float amount": lambda c: c["budget"].update(monthlyRentMax=50.5),
    "string amount": lambda c: c["budget"].update(monthlyRentMax="50"),
    "rent zero": lambda c: c["budget"].update(monthlyRentMax=0),
    "deposit over": lambda c: c["budget"].update(depositMax=50_001),
    "monthly without rent": lambda c: c["budget"].update(monthlyRentMax=None),
    "jeonse with rent": lambda c: c.update(housingType="jeonse", budget={"depositMax": 20000, "monthlyRentMax": 10}),
    "jeonse under": lambda c: c.update(housingType="jeonse", budget={"depositMax": 99, "monthlyRentMax": None}),
    "unknown household": lambda c: c.update(householdType="alone"),
    "unknown district": lambda c: c.update(district="서울시 강남구"),
    "unknown age": lambda c: c.update(ageGroup="20s"),
    "no facilities": lambda c: c.update(facilities=[]),
    "duplicate facility": lambda c: c.update(facilities=["park", "park"]),
    "unknown facility": lambda c: c.update(facilities=["casino"]),
    "location too long": lambda c: c.update(workLocation="가" * 31),
    "location blank": lambda c: c.update(workLocation="   "),
    "location symbols": lambda c: c.update(workLocation="<script>alert(1)</script>"),
    "location digits only": lambda c: c.update(workLocation="12345"),
    "location sql": lambda c: c.update(workLocation="서면'; DROP TABLE x;--"),
}


@pytest.mark.parametrize("name", list(INVALID_CASES))
def test_invalid_conditions_rejected_without_echo(client, store, name):
    body = copy.deepcopy(VALID)
    body["workLocation"] = "합성비밀역"  # 값이 응답에 되돌아오지 않는지 확인용 표식
    INVALID_CASES[name](body)
    r = client.put(URL, json=body)
    assert r.status_code == 400, name
    assert r.json() == {"code": "INVALID_INPUT", "message": "입력한 내용을 확인해 주세요.", "retryable": False}
    assert "합성비밀역" not in r.text and "010-1234-5678" not in r.text and "script" not in r.text
    assert store.count() == 0


def test_malformed_json_and_wrong_content_type(client):
    r = client.put(URL, content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_INPUT"
    r = client.put(URL, content=b"workLocation=x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 400


def test_body_too_large(client):
    r = client.put(URL, content=b"{" + b" " * (70 * 1024) + b"}", headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_cross_site_write_is_rejected(client, store):
    r = client.put(URL, json=VALID, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    r = client.delete("/api/session", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert store.count() == 0
    r = client.put(URL, json=VALID, headers={"Origin": ALLOWED_ORIGIN})
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert r.headers["access-control-allow-credentials"] == "true"


def test_cors_preflight_only_for_allowed_origin(client):
    ok = client.options(URL, headers={"Origin": ALLOWED_ORIGIN, "Access-Control-Request-Method": "PUT", "Access-Control-Request-Headers": "content-type"})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    bad = client.options(URL, headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "PUT"})
    assert "access-control-allow-origin" not in bad.headers


def test_logs_do_not_contain_personal_data_or_token(client, caplog):
    caplog.set_level(logging.DEBUG)
    body = copy.deepcopy(VALID)
    body["workLocation"] = "합성로그역"
    client.put(URL, json=body)
    token = client.cookies.get("mh_sid")
    client.get(URL + "?q=합성쿼리")
    bad = copy.deepcopy(body)
    bad["district"] = "합성구"
    client.put(URL, json=bad)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "합성로그역" not in text and "합성쿼리" not in text and "합성구" not in text
    assert token not in text and "부산진구" not in text
    assert "route=/api/session/conditions status=204" in text
    assert "code=INVALID_INPUT" in text
