"""세션 종료와 생활 조건 저장의 실제 경합(FR-006, NFR-003, COMP-02).

- PUT을 정해진 지점에서 멈춰 두고 다른 스레드의 실제 요청으로 세션을 종료한 뒤 재개한다(순차 호출·sleep에 기대지 않음).
- 종료 전에 만든 요청이 종료 뒤 서버에 도착하는 경우는, 그때의 쿠키를 그대로 실어 나중에 보낸다(네트워크 지연과 같음).
- 본문을 나눠 보내는 경합은 실제 uvicorn 서버와 소켓으로 확인한다. 합성 데이터만 쓰고 DB·ChromaDB는 쓰지 않는다.
"""
import contextlib
import json
import socket
import threading
import time

import pytest
import uvicorn
from tests.session_client import SessionTestClient as TestClient

from app.main import create_app
from app.schemas import LivingConditions
from app.session_generation import GEN_HEADER
from app.sessions import SessionStore, generation_public
from tests.conftest import make_settings
from tests.test_session_api import JEONSE, SESSION, URL, VALID, cookie_name

WAIT_S = 10
EXPIRED_BODY = {"code": "SESSION_EXPIRED", "message": "세션이 종료되었거나 만료되었습니다. 다시 이용해 주세요.", "retryable": False}


class Gate:
    """저장 요청을 본문 검증 뒤·세션 확인과 쓰기 전에 멈춘다. arm() 뒤 처음 도착한 저장 하나만 멈춘다."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.resume = threading.Event()
        self._armed = threading.Event()

    def arm(self) -> None:
        self._armed.set()

    def wait_here(self) -> None:
        if self._armed.is_set():
            self._armed.clear()
            self.reached.set()
            assert self.resume.wait(WAIT_S)


@pytest.fixture
def gate(monkeypatch) -> Gate:
    g = Gate()
    original = LivingConditions.to_session

    def paused(self):
        g.wait_here()
        return original(self)

    monkeypatch.setattr(LivingConditions, "to_session", paused)
    return g


def start(call):
    """call을 다른 스레드에서 실행하고, 결과를 돌려주는 함수를 반환한다."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - 스레드 예외를 테스트로 전달
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def result():
        thread.join(WAIT_S)
        assert not thread.is_alive(), "요청이 끝나지 않음(교착 의심)"
        if "error" in box:
            raise box["error"]
        return box["value"]

    return result


def cookies(*tokens: str | None) -> str:
    return "; ".join(f"{cookie_name(t)}={t}" for t in tokens if t)


def raw(client: TestClient, method: str, path: str, *tokens: str | None, body=None):
    """쿠키 저장소를 공유하지 않도록, 요청을 보낼 때의 쿠키를 직접 지정한다."""
    client.cookies.clear()
    generations = getattr(client.app.state, "test_generations", {})
    proof = [generations[t] for t in tokens if t in generations]
    headers = {}
    header = cookies(*tokens)
    if proof:
        active = [pair for pair in proof if client.app.state.sessions.generation_active(generation_public(pair[1]))]
        if active or method == "PUT":
            name, value = (active or proof)[-1]
            headers[GEN_HEADER] = generation_public(value)
            header = "; ".join(filter(None, [header, *(f"{k}={v}" for k, v in proof)]))
    if header:
        headers["Cookie"] = header
    return client.request(method, path, json=body, headers=headers)


def set_cookies(response) -> dict[str, str]:
    """응답이 바꾸는 쿠키 {이름: 값}. 지우는 쿠키의 값은 빈 문자열."""
    found = {}
    for header in response.headers.get_list("set-cookie"):
        name, value = header.split(";", 1)[0].split("=", 1)
        if name.startswith("mh_gen_"):
            continue  # 초기화 세대 쿠키(C2 5차)는 세션 쿠키가 아니다
        found[name] = value.strip('"')
    return found


def begin(client: TestClient, *tokens: str | None) -> str:
    """새 세션을 시작하고 토큰을 돌려준다."""
    response = raw(client, "POST", SESSION, *tokens)
    assert response.status_code == 204
    fresh = [v for v in set_cookies(response).values() if v]
    assert len(fresh) == 1
    generation = next((k, v) for k, v in client.cookies.items() if k.startswith("mh_gen_"))
    if not hasattr(client.app.state, "test_generations"):
        client.app.state.test_generations = {}
    client.app.state.test_generations[fresh[0]] = generation
    return fresh[0]


def save(client: TestClient, body=VALID) -> str:
    """새 세션에 저장하고 그 토큰을 돌려준다."""
    token = begin(client)
    assert raw(client, "PUT", URL, token, body=body).status_code == 204
    return token


def stored(client: TestClient, *tokens: str | None):
    return raw(client, "GET", URL, *tokens).json()["conditions"]


@pytest.fixture
def put_client(client):
    """멈춰 둘 PUT 전용 클라이언트. 같은 앱(같은 이벤트 루프)을 쓰되 쿠키 저장소는 나눈다."""
    other = TestClient(client.app, base_url="http://testserver")
    other.portal = client.portal
    return other


# ── 서버가 요청을 받은 뒤의 종료 ───────────────────────────
def test_put_paused_while_session_ends_is_not_a_false_success(client, put_client, store, gate):
    token = save(client)
    data = store.lookup(token, touch=False).data
    gate.arm()
    result = start(lambda: raw(put_client, "PUT", URL, token, body=JEONSE))
    assert gate.reached.wait(WAIT_S)
    # 저장이 멈춰 있는 동안에도 종료 요청은 막히지 않는다(잠금을 잡은 채 기다리지 않음).
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    gate.resume.set()
    response = result()
    assert response.status_code == 401
    assert response.json() == EXPIRED_BODY
    # 자기 요청에 실린 끝난 세션의 쿠키만 지운다.
    assert set_cookies(response) == {cookie_name(token): ""}
    assert store.count() == 0
    assert data.conditions is None  # 종료한 세션 객체에도 다시 쓰지 않는다
    assert stored(client, token) is None


def test_new_activity_after_end_creates_its_own_session(client, put_client, store, gate):
    """종료 뒤 새로 시작한 저장은 성공하고, 종료 전부터 진행 중이던 저장은 새 세션을 건드리지 않는다."""
    token = save(client)
    gate.arm()
    result = start(lambda: raw(put_client, "PUT", URL, token, body=JEONSE))
    assert gate.reached.wait(WAIT_S)
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    fresh = save(client, VALID)
    assert fresh != token
    gate.resume.set()
    response = result()
    assert response.status_code == 401
    assert cookie_name(fresh) not in set_cookies(response)
    assert store.count() == 1
    assert stored(client, fresh)["housingType"] == "monthly"


def test_put_paused_while_other_session_ends_still_saves(client, put_client, store, gate):
    mine, other = save(client), save(client)
    gate.arm()
    result = start(lambda: raw(put_client, "PUT", URL, mine, body=JEONSE))
    assert gate.reached.wait(WAIT_S)
    assert raw(client, "DELETE", SESSION, other).status_code == 204
    gate.resume.set()
    assert result().status_code == 204
    assert stored(client, mine)["housingType"] == "jeonse"


def test_put_paused_while_session_idles_out_is_rejected(client, put_client, store, clock, gate):
    token = save(client)
    gate.arm()
    result = start(lambda: raw(put_client, "PUT", URL, token, body=JEONSE))
    assert gate.reached.wait(WAIT_S)
    clock.advance(30 * 60)
    assert store.sweep() == 1
    gate.resume.set()
    assert result().status_code == 401
    assert store.count() == 0


def test_delete_conditions_then_paused_put_keeps_session(client, put_client, store, gate):
    """조건 삭제는 세션 종료가 아니다. 나중에 끝난 저장이 반영된다."""
    token = save(client)
    gate.arm()
    result = start(lambda: raw(put_client, "PUT", URL, token, body=JEONSE))
    assert gate.reached.wait(WAIT_S)
    assert raw(client, "DELETE", URL, token).status_code == 204
    gate.resume.set()
    assert result().status_code == 204
    assert store.count() == 1
    assert stored(client, token)["housingType"] == "jeonse"


def test_many_saves_racing_one_end_leave_nothing_behind():
    """여러 저장과 종료를 동시에 출발시킨다. 종료가 끝나면 어떤 순서였든 데이터가 남지 않는다."""
    for _ in range(15):
        store = SessionStore(30 * 60)
        app = create_app(make_settings(), sessions=store)
        with TestClient(app) as base:
            token = save(base)
            barrier = threading.Barrier(5)

            def request(method, path, body=None, app=app, portal=base.portal, barrier=barrier, token=token):
                c = TestClient(app)
                c.portal = portal
                barrier.wait(WAIT_S)
                return raw(c, method, path, token, body=body)

            saves = [start(lambda: request("PUT", URL, JEONSE)) for _ in range(4)]
            end = start(lambda: request("DELETE", SESSION))
            assert end().status_code == 204
            assert {r().status_code for r in saves} <= {204, 401}
            assert store.count() == 0
            assert stored(base, token) is None


# ── 종료 전에 보낸 요청이 종료 뒤 도착(B1) ──────────────────
def test_put_sent_before_end_and_delivered_after_is_rejected(client, store):
    token = save(client, VALID)
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    response = raw(client, "PUT", URL, token, body=VALID)
    assert response.status_code == 401 and response.json() == EXPIRED_BODY
    assert not any(set_cookies(response).values()), "새 쿠키를 주지 않는다"
    assert store.count() == 0
    assert stored(client, token) is None


def test_delayed_put_cannot_write_into_a_session_started_after_the_end(client, store):
    token = save(client, VALID)
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    fresh = save(client, VALID)
    assert raw(client, "PUT", URL, token, body=JEONSE).status_code == 401
    assert store.count() == 1
    assert stored(client, fresh)["housingType"] == "monthly"


def test_delayed_first_save_without_any_session_is_rejected(client, store):
    """세션이 없던 탭의 저장도 세션 시작 없이는 저장되지 않는다."""
    assert raw(client, "PUT", URL, body=VALID).status_code == 401
    assert store.count() == 0


def test_delayed_start_does_not_hide_or_replace_the_new_session(client, store):
    """종료 전에 보낸 세션 시작은 빈 세션도 만들지 않고, 뒤에 시작된 세션은 유지한다."""
    token = save(client, JEONSE)
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    fresh = save(client, VALID)
    late = raw(client, "POST", SESSION, token)
    assert late.status_code == 401 and not any(set_cookies(late).values())
    assert store.count() == 1 and stored(client, fresh)["housingType"] == "monthly"


@pytest.mark.parametrize("forget", ["record trimmed", "record expired", "server restart"])
def test_ended_session_stays_ended_after_its_record_is_gone(clock, forget):
    """종료 기록이 상한·기한으로 정리되거나 서버가 재시작돼도 이전 쿠키는 저장 권한이 아니다."""
    stores = [SessionStore(30 * 60, max_sessions=3, clock=clock)]
    with TestClient(create_app(make_settings(), sessions=stores[0])) as c:
        token = save(c)
        assert raw(c, "DELETE", SESSION, token).status_code == 204
        if forget == "record trimmed":
            for _ in range(10):
                stores[0].delete(stores[0].create()[0])
        elif forget == "record expired":
            clock.advance(25 * 60 * 60)
            stores[0].sweep()
        else:
            c.app.state.sessions = SessionStore(30 * 60, clock=clock)
        assert c.app.state.sessions.lookup(token, touch=False).reason is None, "기록이 없는 상태"
        count = c.app.state.sessions.count()
        assert raw(c, "PUT", URL, token, body=VALID).status_code == 401
        assert c.app.state.sessions.count() == count
        assert stored(c, token) is None
        # 새 활동은 정상적으로 새 세션을 시작한다.
        assert raw(c, "POST", SESSION, token).status_code == 401
        fresh = begin(c)
        assert raw(c, "PUT", URL, token, fresh, body=JEONSE).status_code == 204
        assert stored(c, fresh)["housingType"] == "jeonse"


# ── 이전 응답의 쿠키(B2) ───────────────────────────────────
def test_old_responses_never_touch_the_new_session_cookie(client, store, clock):
    """이전 세션 요청의 응답이 바꾸는 쿠키 이름은 새 세션의 쿠키 이름과 겹치지 않는다."""
    old = save(client)
    end = raw(client, "DELETE", SESSION, old)
    fresh = save(client)
    late = [end] + [raw(client, m, p, old, body=b) for m, p, b in (
        ("GET", URL, None), ("PUT", URL, VALID), ("DELETE", URL, None), ("DELETE", SESSION, None))]
    clock.advance(30 * 60)  # 두 번째 세션도 만료시켜 401 응답을 만든다.
    newest = save(client)
    expired = raw(client, "GET", URL, fresh)
    assert expired.status_code == 401
    late.append(expired)
    for response in late:
        assert cookie_name(newest) not in set_cookies(response)
        assert not any(set_cookies(response).values())
    for response in late[:-1]:
        assert cookie_name(fresh) not in set_cookies(response)
    assert set_cookies(end) == {cookie_name(old): ""}
    assert set_cookies(expired) == {cookie_name(fresh): ""}
    assert stored(client, newest) is not None


def test_live_session_wins_over_old_cookies_and_clears_only_them(client, store, clock):
    expired = save(client)
    clock.advance(30 * 60)
    ended = save(client)
    raw(client, "DELETE", SESSION, ended)
    live = save(client, JEONSE)
    for order in ((expired, ended, live), (live, ended, expired)):
        response = raw(client, "GET", URL, *order)
        assert response.status_code == 200 and response.json()["conditions"]["housingType"] == "jeonse"
        assert set_cookies(response) == {cookie_name(expired): "", cookie_name(ended): ""}
    assert raw(client, "GET", URL, expired, ended).status_code == 401


def test_concurrent_starts_converge_on_the_last_saved_session(client, store):
    """쿠키 없는 두 탭이 동시에 시작하면 세션이 둘 생기지만, 조회는 항상 마지막 저장을 돌려준다."""
    a, b = begin(client), begin(client)
    assert raw(client, "PUT", URL, a, body=VALID).status_code == 204
    assert raw(client, "PUT", URL, b, body=JEONSE).status_code == 204
    assert stored(client, a, b)["housingType"] == stored(client, b, a)["housingType"] == "jeonse"
    assert raw(client, "PUT", URL, a, body=VALID).status_code == 204
    assert stored(client, b, a)["housingType"] == "monthly"
    # 조건 삭제는 실려 온 세션 모두에 적용되어, 가려진 세션의 값이 다시 나타나지 않는다.
    assert raw(client, "DELETE", URL, a, b).status_code == 204
    assert stored(client, a, b) is None and stored(client, a) is None and stored(client, b) is None


# ── 종료·만료·상한 정리 구분(B8) ────────────────────────────
def test_reasons_are_distinguished(clock):
    small = SessionStore(30 * 60, max_sessions=2, clock=clock)
    idle, _ = small.create()
    clock.advance(30 * 60)
    assert (small.lookup(idle).status, small.lookup(idle).reason) == ("expired", "idle")
    ended, _ = small.create()
    small.delete(ended)
    assert (small.lookup(ended).status, small.lookup(ended).reason) == ("missing", "ended")
    # C6(3차): 정리는 빈 세션만. 생활 조건이 있는 세션은 새 빈 세션 때문에 지우지 않는다.
    evicted, _ = small.create()  # 빈 세션
    kept, data = small.create()
    data.conditions = {"x": 1}
    small.create()  # 상한(2): 가장 오래된 빈 세션이 정리된다
    assert (small.lookup(evicted).status, small.lookup(evicted).reason) == ("expired", "evicted")
    assert small.lookup(kept).status == "active" and data.conditions == {"x": 1}
    assert small.lookup("A" * 43).reason is None


def test_full_store_rejects_new_session_and_keeps_existing_conditions(clock):
    """C6(3차): 두 자리가 모두 생활 조건 세션이면 새 빈 세션을 거부하고(503), 기존 조건은 그대로 둔다."""
    small = SessionStore(30 * 60, max_sessions=2, clock=clock)
    with TestClient(create_app(make_settings(), sessions=small)) as c:
        first = save(c)
        other = TestClient(c.app)
        other.portal = c.portal
        second = save(other)
        third = TestClient(c.app)
        third.portal = c.portal
        r = third.post("/api/session")
        assert r.status_code == 503 and r.json()["code"] == "SERVICE_UNAVAILABLE" and not any(set_cookies(r).values())
        assert small.lookup(first, touch=False).status == "active" and small.lookup(second, touch=False).status == "active"
        assert raw(c, "GET", URL, first).json()["conditions"] is not None
        clock.advance(30 * 60)  # 미사용 만료로 자리가 나면 다시 시작할 수 있다
        assert third.post("/api/session").status_code == 204

def test_put_started_after_expiry_is_rejected_before_body_even_after_explicit_end(client, put_client, store, clock, gate):
    token = save(client)
    clock.advance(30 * 60)
    assert store.sweep() == 1
    gate.arm()
    assert raw(put_client, "PUT", URL, token, body=JEONSE).status_code == 401
    assert raw(client, "DELETE", SESSION, token).status_code == 204
    assert store.lookup(token, touch=False).reason == "ended"
    assert raw(put_client, "PUT", URL, token, body=JEONSE).status_code == 401
    assert not gate.reached.is_set()
    assert store.count() == 0


def test_records_are_bounded_even_without_sweep(clock):
    small = SessionStore(30 * 60, max_sessions=5, clock=clock)
    for _ in range(50):
        small.delete(small.create()[0])
    assert len(small._tombstones) <= 5
    for _ in range(50):
        small.delete("A" * 43)  # 알 수 없는 토큰은 기록하지 않는다.
    assert len(small._tombstones) <= 5


# ── 실제 서버·소켓 ─────────────────────────────────────────
@contextlib.contextmanager
def live_server(store: SessionStore):
    """(포트, PUT이 서버에 도착했음을 알리는 이벤트)"""
    arrived = threading.Event()
    app = create_app(make_settings(), sessions=store)

    async def watched(scope, receive, send):
        async def notify():
            message = await receive()
            if scope.get("method") == "PUT":
                arrived.set()
            return message

        await app(scope, notify if scope["type"] == "http" else receive, send)

    server = uvicorn.Server(uvicorn.Config(watched, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + WAIT_S
    while not server.started:
        assert time.monotonic() < deadline, "서버 시작 실패"
        time.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1], arrived
    finally:
        server.should_exit = True
        thread.join(WAIT_S)


def head(method: str, path: str, token: tuple[str, tuple[str, str]] | None, length: int) -> bytes:
    lines = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1", "Connection: close", f"Content-Length: {length}"]
    if length:
        lines.append("Content-Type: application/json")
    if token:
        sid, (name, value) = token
        lines.extend([f"Cookie: {cookies(sid)}; {name}={value}", f"{GEN_HEADER}: {generation_public(value)}"])
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def read_all(sock: socket.socket) -> tuple[int, str]:
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    text = data.decode()
    return int(text.split(" ", 2)[1]), text


def exchange(port: int, method: str, path: str, token: tuple[str, tuple[str, str]] | None, body: bytes = b"") -> tuple[int, str]:
    with socket.create_connection(("127.0.0.1", port), timeout=WAIT_S) as sock:
        sock.sendall(head(method, path, token, len(body)) + body)
        return read_all(sock)


def live_save(port: int, body: dict) -> tuple[str, tuple[str, str]]:
    status, text = exchange(port, "POST", SESSION, None)
    assert status == 204
    sid = text.split("mh_sid_", 1)[1].split("=", 1)[1].split(";", 1)[0]
    gen_name, gen_value = text[text.index("mh_gen_"):].split(";", 1)[0].split("=", 1)
    token = (sid, (gen_name, gen_value))
    assert exchange(port, "PUT", URL, token, as_json(body))[0] == 204
    return token


def as_json(body: dict) -> bytes:
    return json.dumps(body, ensure_ascii=False).encode()


def test_slow_body_put_started_before_end_does_not_revive_session():
    """본문이 다 오기 전에 세션이 끝나면, 나중에 도착한 본문으로 세션을 되살리거나 성공으로 답하지 않는다."""
    store = SessionStore(30 * 60)
    body = as_json(JEONSE)
    with live_server(store) as (port, arrived):
        token = live_save(port, VALID)
        arrived.clear()
        with socket.create_connection(("127.0.0.1", port), timeout=WAIT_S) as sock:
            sock.sendall(head("PUT", URL, token, len(body)) + body[:10])
            assert arrived.wait(WAIT_S), "서버가 나눠 온 본문을 받기 시작하지 않음"
            assert exchange(port, "DELETE", SESSION, token)[0] == 204
            fresh = live_save(port, VALID)
            sock.sendall(body[10:])
            status, text = read_all(sock)
        assert status == 401 and "SESSION_EXPIRED" in text
        assert cookie_name(fresh[0]) not in text
        assert store.count() == 1
        assert "monthly" in exchange(port, "GET", URL, fresh)[1]


def test_live_server_normal_save_load_delete_cycle():
    store = SessionStore(30 * 60)
    with live_server(store) as (port, _):
        token = live_save(port, VALID)
        assert "monthly" in exchange(port, "GET", URL, token)[1]
        assert exchange(port, "PUT", URL, token, as_json(JEONSE))[0] == 204
        assert "jeonse" in exchange(port, "GET", URL, token)[1]
        assert exchange(port, "DELETE", URL, token)[0] == 204
        assert '"conditions":null' in exchange(port, "GET", URL, token)[1]
        assert exchange(port, "DELETE", SESSION, token)[0] == 204
        assert store.count() == 0


# ── 저장소 단위 ────────────────────────────────────────────
def test_save_checks_and_writes_under_the_same_lock(store):
    """종료 전이면 저장되고 종료 뒤이면 아무것도 쓰지 않는다."""
    token, data = store.create()
    assert store.save_conditions([token], {"x": 1}).data is data
    assert data.conditions == {"x": 1}
    store.delete(token)
    assert store.save_conditions([token], {"x": 2}).data is None
    assert data.conditions is None and store.count() == 0


def test_save_extends_activity_and_start_respects_max_sessions(clock):
    small = SessionStore(30 * 60, max_sessions=2, clock=clock)
    token, _ = small.create()
    clock.advance(29 * 60)
    assert small.save_conditions([token], {"x": 1}).data is not None
    clock.advance(29 * 60)
    assert small.lookup(token).status == "active"
    for _ in range(3):
        assert small.start([]).new_token
    assert small.count() == 2
