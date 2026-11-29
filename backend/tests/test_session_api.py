"""생활 조건 서버 세션 API(FR-006, UC-006, NFR-003) 통합 테스트. 합성 데이터만 사용."""
import copy
import logging

import pytest
from tests.session_client import SessionTestClient as TestClient

from app.main import create_app
from app.sessions import public_id
from tests.conftest import ALLOWED_ORIGIN, make_settings

URL = "/api/session/conditions"
SESSION = "/api/session"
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


def cookie_name(token: str) -> str:
    return f"mh_sid_{public_id(token)}"


def sid(client) -> str | None:
    """브라우저에 남아 있는 세션 토큰(쿠키 이름은 세션마다 다르다)."""
    found = [c.value for c in client.cookies.jar if c.name.startswith("mh_sid_")]
    assert len(found) <= 1
    return found[0] if found else None


def put(client, body):
    """프론트와 같은 저장 순서: 세션 시작(멱등) → 저장."""
    assert client.post(SESSION).status_code == 204
    return client.put(URL, json=body)


def test_get_without_session_returns_null_and_sets_no_cookie(client):
    r = client.get(URL)
    assert r.status_code == 200
    assert r.json() == {"conditions": None}
    assert "set-cookie" not in r.headers
    assert r.headers["cache-control"] == "no-store"


def test_put_then_get_returns_normalized_conditions(client, store):
    started = client.post(SESSION)
    assert started.status_code == 204 and started.content == b""
    header = cookie_header(started)
    assert header.startswith(f"{cookie_name(sid(client))}={sid(client)};")
    assert "HttpOnly" in header and "SameSite=lax" in header and "Path=/api" in header
    assert "Max-Age" not in header and "expires" not in header.lower()  # 세션 쿠키
    assert store.count() == 1
    r = client.put(URL, json=VALID)
    assert r.status_code == 204 and "set-cookie" not in r.headers

    got = client.get(URL).json()["conditions"]
    assert got["workLocation"] == "서면역"
    assert got["facilities"] == ["subway-area", "park"]  # 정해진 순서로 정리
    assert got["budget"] == {"depositMax": 1000, "monthlyRentMax": 50}
    assert got["district"] == "부산진구" and got["ageGroup"] == "19-34"


def test_optional_fields_are_omitted_and_jeonse_budget(client):
    assert put(client, JEONSE).status_code == 204
    got = client.get(URL).json()["conditions"]
    assert "ageGroup" not in got and "district" not in got
    assert got["budget"] == {"depositMax": 20000, "monthlyRentMax": None}


def test_overwrite_keeps_same_session(client, store):
    put(client, VALID)
    token = sid(client)
    again = client.post(SESSION)
    assert again.status_code == 204 and "set-cookie" not in again.headers  # 기존 세션 재사용
    second = client.put(URL, json=JEONSE)
    assert "set-cookie" not in second.headers
    assert sid(client) == token
    assert store.count() == 1
    assert client.get(URL).json()["conditions"]["housingType"] == "jeonse"


def test_sessions_are_isolated(store):
    app = create_app(make_settings(), sessions=store)
    with TestClient(app) as a, TestClient(app) as b:
        assert put(a, VALID).status_code == 204
        assert b.get(URL).json() == {"conditions": None}
        assert put(b, JEONSE).status_code == 204
        assert a.get(URL).json()["conditions"]["housingType"] == "monthly"
        assert b.get(URL).json()["conditions"]["housingType"] == "jeonse"
        assert sid(a) != sid(b)
        assert store.count() == 2


def test_forged_or_malformed_cookie_is_ignored(client):
    put(client, VALID)
    real = sid(client)
    forged = "A" * 43
    # 모르는 토큰, 형식이 다른 값, 이름과 값이 어긋난 쿠키, 이전 형식의 이름은 모두 세션으로 보지 않는다.
    for name, value in [(cookie_name(forged), forged), ("mh_sid_0123456789abcdef", "../../etc'--"),
                        ("mh_sid_0123456789abcdef", real), (cookie_name(forged), real), ("mh_sid", real)]:
        client.cookies.clear()
        client.cookies.set(name, value, path="/api")
        assert client.get(URL).json() == {"conditions": None}
        assert client.put(URL, json=JEONSE).status_code == 401
    client.cookies.clear()
    client.cookies.set(cookie_name(real), real, path="/api")
    assert client.get(URL).json()["conditions"]["housingType"] == "monthly"


def test_idle_expiry_deletes_data_and_reports_session_expired(client, store, clock):
    put(client, VALID)
    token = sid(client)
    session_data = store.lookup(token, touch=False).data
    clock.advance(30 * 60)
    r = client.get(URL)
    assert r.status_code == 401
    assert r.json()["code"] == "SESSION_EXPIRED" and r.json()["retryable"] is False
    assert cookie_header(r).startswith(f'{cookie_name(token)}=""') and "Max-Age=0" in cookie_header(r)
    assert store.count() == 0
    assert session_data.conditions is None  # 메모리에서도 실제로 지움


def test_activity_extends_session(client, clock):
    put(client, VALID)
    for _ in range(3):
        clock.advance(29 * 60)
        assert client.get(URL).status_code == 200
    # 다른 API 요청(세션 쿠키 포함)도 활동으로 센다
    clock.advance(29 * 60)
    client.get("/api/health/live")
    clock.advance(29 * 60)
    assert client.get(URL).json()["conditions"] is not None


def test_put_after_expiry_needs_new_session(client, store, clock):
    """만료된 세션에는 저장하지 않는다. 새 활동은 세션 시작 뒤 새 세션에 저장한다."""
    put(client, VALID)
    old = sid(client)
    clock.advance(31 * 60)
    rejected = client.put(URL, json=JEONSE)
    assert rejected.status_code == 401 and rejected.json()["code"] == "SESSION_EXPIRED"
    assert store.count() == 0
    assert put(client, JEONSE).status_code == 204
    assert sid(client) != old
    assert client.get(URL).json()["conditions"]["housingType"] == "jeonse"
    assert store.count() == 1


def test_sweep_removes_expired_sessions(client, store, clock):
    put(client, VALID)
    clock.advance(30 * 60)
    assert store.sweep() == 1
    assert store.count() == 0


def test_delete_conditions_keeps_session(client, store):
    put(client, VALID)
    r = client.delete(URL)
    assert r.status_code == 204
    assert client.get(URL).json() == {"conditions": None}
    assert store.count() == 1


def test_end_session_deletes_everything_and_cookie(client, store):
    put(client, VALID)
    token = sid(client)
    data = store.lookup(token, touch=False).data
    data.add_turn("이전 질문", "이전 답변")
    r = client.delete("/api/session")
    assert r.status_code == 204
    assert cookie_header(r).startswith(f'{cookie_name(token)}=""') and "Max-Age=0" in cookie_header(r)
    assert store.count() == 0
    assert data.conditions is None and data.recent_turns() == []
    # 명시적으로 종료한 세션 토큰은 만료가 아니라 없음으로 처리
    client.cookies.clear()
    client.cookies.set(cookie_name(token), token, path="/api")
    assert client.get(URL).json() == {"conditions": None}


def test_put_without_session_is_rejected_and_stores_nothing(client, store):
    r = client.put(URL, json=VALID)
    assert r.status_code == 401
    assert r.json() == {"code": "SESSION_EXPIRED", "message": "세션이 종료되었거나 만료되었습니다. 다시 이용해 주세요.", "retryable": False}
    assert "set-cookie" not in r.headers and store.count() == 0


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
    assert client.post(SESSION).status_code == 204
    body = copy.deepcopy(VALID)
    body["workLocation"] = "합성비밀역"  # 값이 응답에 되돌아오지 않는지 확인용 표식
    INVALID_CASES[name](body)
    r = client.put(URL, json=body)
    assert r.status_code == 400, name
    assert r.json() == {"code": "INVALID_INPUT", "message": "입력한 내용을 확인해 주세요.", "retryable": False}
    assert "합성비밀역" not in r.text and "010-1234-5678" not in r.text and "script" not in r.text
    assert store.count() == 1 and client.get(URL).json()["conditions"] is None


def test_malformed_json_and_wrong_content_type(client):
    assert client.post(SESSION).status_code == 204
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
    for method in ("post", "delete"):
        r = getattr(client, method)(SESSION, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
    assert store.count() == 0
    assert client.post(SESSION, headers={"Origin": ALLOWED_ORIGIN}).status_code == 204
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
    put(client, body)
    token = sid(client)
    client.get(URL + "?q=합성쿼리")
    bad = copy.deepcopy(body)
    bad["district"] = "합성구"
    client.put(URL, json=bad)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "합성로그역" not in text and "합성쿼리" not in text and "합성구" not in text
    assert token not in text and "부산진구" not in text
    assert "route=/api/session/conditions status=204" in text
    assert "code=INVALID_INPUT" in text


# 검증 오류 위치(loc)에는 사용자가 만든 JSON 키가 들어올 수 있다. DEBUG 로그에도 남기지 않는다(NFR-006).
USER_KEYS = ["010-1234-5678", "합성비밀키", "sk-synthetic-secret", "900101-1234567", "line\nbreak-synthetic"]


@pytest.mark.parametrize("nested", [False, True], ids=["top", "nested"])
@pytest.mark.parametrize("key", USER_KEYS, ids=["phone", "korean", "api-key", "rrn", "newline"])
def test_debug_log_does_not_contain_user_json_keys(client, caplog, key, nested):
    assert client.post(SESSION).status_code == 204
    caplog.set_level(logging.DEBUG)
    body = copy.deepcopy(VALID)
    (body["budget"] if nested else body)[key] = "합성값"
    r = client.put(URL, json=body)
    assert r.status_code == 400
    assert r.json() == {"code": "INVALID_INPUT", "message": "입력한 내용을 확인해 주세요.", "retryable": False}
    text = "\n".join(r.getMessage() + repr(r.args) for r in caplog.records)
    assert key not in text and repr(key)[1:-1] not in text and "합성값" not in text
    # 진단에 필요한 고정 분류와 허용 스키마 필드 이름은 남는다.
    assert "validation_failed" in text and "extra_forbidden" in text
    assert ("budget" in text) is nested


def test_debug_log_keeps_schema_field_names_and_error_types(client, caplog):
    assert client.post(SESSION).status_code == 204
    caplog.set_level(logging.DEBUG)
    body = copy.deepcopy(VALID)
    del body["housingType"]
    body["budget"]["monthlyRentMax"] = "합성금액"
    body["facilities"] = ["합성시설"]
    assert client.put(URL, json=body).status_code == 400
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "missing:body.housingType" in text and "budget.monthlyRentMax" in text and "facilities" in text
    assert "합성금액" not in text and "합성시설" not in text


def test_debug_log_is_bounded_and_safe_for_many_keys_and_non_object_bodies(client, caplog):
    assert client.post(SESSION).status_code == 204
    caplog.set_level(logging.DEBUG)
    body = copy.deepcopy(VALID) | {f"합성키{i}": i for i in range(500)}
    assert client.put(URL, json=body).status_code == 400
    for raw_body in ('["합성"]', '"secret-text"', '{"secret-key": ', "null", "[]"):
        r = client.put(URL, content=raw_body.encode(), headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json()["code"] == "INVALID_INPUT"
    logs = [r.getMessage() for r in caplog.records if r.name == "movehome.error"]
    assert logs and all(len(m) < 600 for m in logs)
    joined = "\n".join(logs)
    assert "합성" not in joined and "secret" not in joined
