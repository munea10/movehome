"""세션 식별 머리글(H3·C1·C4·C6·B9). 응답이 어느 세션의 것인지, 기대한 세션이 아니면 쓰지 않는지."""
import asyncio

from tests.session_client import SessionTestClient as TestClient

from app.main import _sweep_forever, create_app
from app.sessions import SessionStore
from tests.conftest import make_settings

URL = "/api/session/conditions"
COND = {"workLocation": "합성역", "householdType": "single", "housingType": "jeonse", "budget": {"depositMax": 10000, "monthlyRentMax": None}, "facilities": ["park"]}
H = "X-MoveHome-Session"


def sid(response):
    return response.headers.get(H)


def test_start_and_reads_tell_which_session(client):
    r = client.post("/api/session")
    first = sid(r)
    assert r.status_code == 204 and len(first) == 16
    assert sid(client.post("/api/session")) == first  # 멱등
    assert sid(client.get(URL)) == first
    assert client.put(URL, json=COND, headers={H: first}).status_code == 204


def test_delayed_save_from_ended_session_never_writes_into_new_one(client):
    """C1: 이전 세션에서 시작한 저장이 늦게 도착해도 새 세션 조건을 덮어쓰지 않는다."""
    old = sid(client.post("/api/session"))
    client.delete("/api/session")
    new = sid(client.post("/api/session"))
    assert new != old
    client.put(URL, json=COND | {"workLocation": "새 세션"}, headers={H: new})
    late = client.put(URL, json=COND | {"workLocation": "이전 세션"}, headers={H: old})  # 쿠키는 새 세션 것만 실려 있다
    assert late.status_code == 401 and old in late.headers["X-MoveHome-Session-Closed"]
    assert client.get(URL, headers={H: new}).json()["conditions"]["workLocation"] == "새 세션"


def test_reset_of_old_session_does_not_clear_new_one(client):
    old = sid(client.post("/api/session"))
    client.delete("/api/session")
    new = sid(client.post("/api/session"))
    client.put(URL, json=COND, headers={H: new})
    r = client.delete(URL, headers={H: old})
    assert r.status_code == 401 and old in r.headers["X-MoveHome-Session-Closed"]
    assert client.get(URL).json()["conditions"] is not None


def test_end_reports_ended_sessions(client):
    first = sid(client.post("/api/session"))
    r = client.delete("/api/session")
    assert r.status_code == 204 and first in r.headers["X-MoveHome-Session-Closed"]
    r = client.get(URL, headers={H: first})
    assert r.status_code == 401 and first in r.headers["X-MoveHome-Session-Closed"]


def test_malformed_expected_session_is_treated_as_closed(client):
    client.post("/api/session")
    assert client.put(URL, json=COND, headers={H: "../../etc"}).status_code == 401


def test_headers_are_exposed_for_cors():
    app = create_app(make_settings(cors_origins="http://localhost:5173"))
    with TestClient(app) as c:
        r = c.options("/api/session", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "PUT", "Access-Control-Request-Headers": "x-movehome-session"})
        assert "x-movehome-session" in r.headers.get("access-control-allow-headers", "").lower()
        r = c.post("/api/session", headers={"Origin": "http://localhost:5173"})
        assert "x-movehome-session" in r.headers.get("access-control-expose-headers", "").lower()


def test_sweeper_deletes_right_after_expiry(clock):
    """B9: 요청이 없어도 만료 시각 직후에 메모리에서 지운다(정리 주기 60초를 기다리지 않는다)."""
    store = SessionStore(0.2, clock=__import__("time").monotonic)
    _, data = store.create()
    data.conditions = {"x": 1}

    async def run():
        task = asyncio.create_task(_sweep_forever(store, 60))
        await asyncio.sleep(0.35)
        task.cancel()
    asyncio.run(run())
    assert store.count() == 0 and data.conditions is None


# ── C2(3차): Web Locks가 없어 같은 브라우저 탭들이 동시에 세션을 만들었을 때 ──────

def cookies_for(app_client, store, tokens):
    from app.sessions import public_id
    name = app_client.app.state.settings.session_cookie_name
    return {f"{name}_{public_id(t)}": t for t in tokens}


def test_empty_duplicate_sessions_merge_into_one(client, store):
    """Codex 재현: Web Locks 없이 세 탭이 동시에 시작하면 쿠키 3개가 남았다. 다음 요청에서 데이터 없는 중복을 하나로 합친다."""
    from app.sessions import public_id
    assert client.get(URL, headers={"X-MoveHome-Generation": "none"}).status_code == 200
    tokens = [store.create()[0] for _ in range(3)]
    for name, value in cookies_for(client, store, tokens).items():
        client.cookies.set(name, value, path="/api")
    old = public_id(tokens[2])
    r = client.put(URL, json=COND, headers={H: old})  # 나중에 만든(빈) 세션을 기대한 저장
    assert r.status_code == 204
    kept = sid(r)
    assert kept != old and r.headers["X-MoveHome-Session-Moved"].count(",") == 2
    assert "X-MoveHome-Session-Closed" not in r.headers  # 합친 세션은 '만료'가 아니다(화면 데이터를 지우지 않는다)
    assert store.count() == 1 and client.get(URL, headers={H: kept}).json()["conditions"]["workLocation"] == "합성역"
    assert client.get(URL, headers={H: old}).status_code == 200  # 합쳐진 식별자로 온 늦은 요청도 남은 세션으로 처리


def test_sessions_with_data_are_never_merged(client, store):
    a, da = store.create()
    b, db = store.create()
    da.conditions = {"workLocation": "A"}
    db.conditions = {"workLocation": "B"}
    for name, value in cookies_for(client, store, [a, b]).items():
        client.cookies.set(name, value, path="/api")
    client.get(URL)
    assert store.count() == 2 and da.conditions and db.conditions


def test_duplicate_with_running_request_is_not_merged(client, store):
    from app.cancel import CallScope
    a, _ = store.create()
    b, db = store.create()
    db.scopes.add(CallScope(10**9))
    for name, value in cookies_for(client, store, [a, b]).items():
        client.cookies.set(name, value, path="/api")
    client.get(URL)
    assert store.count() == 2


# ── C2(4차, Codex): 종료 전에 시작해 종료 뒤에 도착한 세션 시작 응답의 쿠키 ──────────

S = "X-MoveHome-Start"
REVOKE = "X-MoveHome-Start-Revoke"
CLOSED = "X-MoveHome-Session-Closed"


def _cookie_of(response, client):
    """응답의 Set-Cookie에서 세션 쿠키(이름, 값). 보류된 응답처럼 브라우저에 아직 넣지 않은 채 들고 있는다."""
    prefix = f"{client.app.state.settings.session_cookie_name}_"
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name.startswith(prefix) and "Max-Age=0" not in rest and 'expires=Thu, 01 Jan 1970' not in rest:
            return name, rest.split(";")[0]
    return None


def test_late_start_cookie_after_end_cannot_save_or_restore(store):
    """Codex 재현: 두 시작 중 하나의 응답이 보류된 채 먼저 받은 세션에 저장 → 종료 → 보류된 응답(쿠키)이 늦게 도착 →
    종료 전 초안을 담은 PUT이 204, GET으로 다시 조회됐다. 종료 전에 시작한 그 시작을 종료와 함께 무효화한다."""
    app = create_app(make_settings(), sessions=store)
    with TestClient(app) as a, TestClient(app) as late:
        held = late.post("/api/session", headers={S: "b" * 32})  # 서버는 세션을 만들었고 응답은 브라우저에 아직 도착하지 않음
        late_cookie = _cookie_of(held, late)
        assert held.status_code == 204 and late_cookie
        late.cookies.clear()
        first = sid(a.post("/api/session", headers={S: "a" * 32}))
        assert a.put(URL, json=COND, headers={H: first}).status_code == 204
        end = a.delete("/api/session", headers={REVOKE: "b" * 32})  # 종료하는 탭이 아는 끝나지 않은 시작
        assert end.status_code == 204 and {first, sid(held)} <= set(end.headers[CLOSED].split(","))
        late.cookies.set(*late_cookie, path="/api")  # 보류된 응답의 쿠키가 이제 도착
        put = late.put(URL, json=COND | {"workLocation": "종료 전 초안"})
        assert put.status_code == 401 and put.json()["code"] == "SESSION_EXPIRED"
        got = late.get(URL)
        assert got.status_code in (200, 401) and (got.status_code == 401 or got.json()["conditions"] is None)
        assert store.count() == 0


def test_start_revoked_before_it_arrives_never_creates_a_session(client, store):
    """종료 때 아직 서버에 도착하지 않은 시작: 도착해도 세션을 만들지 않고(쿠키 없음) 401. 종료 뒤 새로 시작한 값은 정상."""
    assert client.delete("/api/session/starts", headers={REVOKE: "c" * 32}).status_code == 204
    late = client.post("/api/session", headers={S: "c" * 32})
    assert late.status_code == 401 and late.json()["code"] == "SESSION_EXPIRED" and not late.headers.get_list("set-cookie")
    assert store.count() == 0
    fresh = client.post("/api/session", headers={S: "d" * 32})
    assert fresh.status_code == 204 and store.count() == 1
    assert client.put(URL, json=COND, headers={H: sid(fresh)}).status_code == 204
    assert client.get(URL, headers={H: sid(fresh)}).json()["conditions"]["workLocation"] == "합성역"


def test_revoking_starts_does_not_touch_other_sessions(client, store):
    """종료를 알게 된 탭의 무효화는 그 시작이 만든 세션만 닫는다. 쿠키에 실린 새 세션(종료 뒤 시작)은 그대로다."""
    new = sid(client.post("/api/session", headers={S: "e" * 32}))
    client.put(URL, json=COND, headers={H: new})
    r = client.delete("/api/session/starts", headers={REVOKE: "f" * 32})  # 다른(존재하지 않는) 시작
    assert r.status_code == 204 and CLOSED not in r.headers
    assert client.get(URL, headers={H: new}).json()["conditions"]["workLocation"] == "합성역"
    # 이미 쿠키가 있어 기존 세션을 돌려받은 시작은 그 세션을 만든 것이 아니므로 무효화해도 닫지 않는다
    assert sid(client.post("/api/session", headers={S: "1" * 32})) == new
    assert client.delete("/api/session/starts", headers={REVOKE: "1" * 32}).status_code == 204
    assert client.get(URL, headers={H: new}).json()["conditions"] is not None


def test_old_clients_without_start_values_behave_as_before(client, store):
    first = sid(client.post("/api/session"))
    assert client.put(URL, json=COND, headers={H: first}).status_code == 204
    assert client.delete("/api/session", headers={REVOKE: "not-a-value,../x"}).status_code == 204
    assert sid(client.post("/api/session")) != first


def test_start_records_are_bounded_and_expire(clock):
    store = SessionStore(30 * 60, max_sessions=3, clock=clock)
    for i in range(6):
        store.revoke_starts([f"{i:032x}"])
        store.start([], f"{i + 100:032x}")
    assert len(store._revoked_starts) <= 3 and len(store._starts) <= 3
    clock.now += 11 * 60
    store.revoke_starts([])
    assert not store._revoked_starts and not store._starts  # 10분 뒤 지운다(영구 기록 아님)


def test_start_headers_are_allowed_for_cors():
    app = create_app(make_settings(cors_origins="http://localhost:5173"))
    with TestClient(app) as c:
        r = c.options("/api/session", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE",
                                               "Access-Control-Request-Headers": "x-movehome-start,x-movehome-start-revoke"})
        allowed = r.headers.get("access-control-allow-headers", "").lower()
        assert "x-movehome-start" in allowed and "x-movehome-start-revoke" in allowed
