"""C2 5차(초기화 뒤 이전 탭의 복원 차단)·H7 5차(외부 AI 취소·제한 시간)·이미지 분석 세션 취소.

실제 외부 API·실제 개인정보를 쓰지 않는다. 합성 제공자(로컬 HTTP 서버·정체 TCP 서버)와 합성 VLM만 쓴다.
"""
import socket
import threading
import time
from http.cookies import SimpleCookie

import pytest
from fastapi.testclient import TestClient

from app.ai import AIError
from app.cancel import CANCEL_WAIT_S, CallScope
from app.main import create_app
from app.sessions import SessionStore
from app.vision import OutboundImage, Redaction
from tests.conftest import FakeClock, make_settings
from tests.images import multipart, png
from tests.test_image_api import NOTICE, OCR
from tests.test_transport_boundary import HOST, Provider, call, in_thread, make, provider_server, stalled_dns  # noqa: F401

URL = "/api/session/conditions"
COND = {"workLocation": "합성역", "householdType": "single", "housingType": "jeonse", "budget": {"depositMax": 10000, "monthlyRentMax": None}, "facilities": ["park"]}
OLD = COND | {"workLocation": "초기화 전 합성역"}
S, G, RESET, CLOSED, CONV = "X-MoveHome-Session", "X-MoveHome-Generation", "X-MoveHome-Generation-Reset", "X-MoveHome-Session-Closed", "X-MoveHome-Conversation"


def set_cookies(response) -> dict[str, tuple[str, str]]:
    found = {}
    for header in response.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        cookie.load(header)
        for name, morsel in cookie.items():
            found[name] = (morsel.value, header)
    return found


class Tab:
    """같은 브라우저(쿠키 공유)의 한 탭. 탭이 기억하는 세션·세대를 머리글로 보낸다(프론트 client.ts와 같은 규칙)."""

    def __init__(self, client: TestClient):
        self.client, self.session, self.generation = client, None, None

    def request(self, method, path, **kwargs):
        headers = dict(kwargs.pop("headers", {}))
        if path == "/api/session" and method == "POST" and self.generation is None and self.client.cookies:
            self.request("GET", URL)
        if self.session:
            headers[S] = self.session
        if self.generation:
            headers[G] = self.generation
        elif path == URL and method == "GET":
            headers[G] = "none"
        sent = self.generation
        r = self.client.request(method, path, headers=headers, **kwargs)
        value = r.headers.get(G)
        if value is not None:  # session.ts noteGeneration과 같은 규칙
            new = value or "none"
            if r.headers.get(RESET) == "1":
                self.generation, self.session = new, None  # 데이터를 지우고 새 세대
            elif self.generation is None or (new != "none" and new != self.generation and sent == self.generation):
                self.generation = new
        if method == "DELETE" and path == "/api/session" and r.status_code == 204:
            self.session = None  # 종료한 탭은 세션에서 풀린다
        elif r.status_code < 400 and r.headers.get(S):
            self.session = r.headers[S]
        return r


@pytest.fixture
def store():
    return SessionStore(30 * 60, clock=FakeClock())


@pytest.fixture
def browser(store):
    app = create_app(make_settings(), sessions=store)
    with TestClient(app, base_url="http://testserver") as c:
        yield c


# ── C2: 초기화 뒤 이전 탭 ──────────────────────────────────────────

def test_codex_repro_bound_tab_cannot_restore_after_other_tab_reset(browser):
    """Codex 재현: Web Locks·BroadcastChannel 없음. 탭 A 초기화(DELETE 204) 뒤 탭 B가 이전 조건을 저장(PUT)하면 204였고 GET이 되살렸다."""
    a, b = Tab(browser), Tab(browser)
    assert b.request("GET", URL).status_code == 200  # 탭 B가 열리며 세대를 확보한다.
    assert a.request("POST", "/api/session").status_code == 204
    assert a.request("PUT", URL, json=OLD).status_code == 204
    assert b.request("GET", URL).json()["conditions"]["workLocation"] == "초기화 전 합성역"  # B도 같은 세션에 묶임
    old_session = b.session
    assert a.request("DELETE", "/api/session").status_code == 204
    # 탭 B는 알림을 받지 못했다: 저장 전 세션 시작 → 끝난 세션이므로 새 세션을 만들지 않는다(이전에는 새 세션을 만들어 옮겼다)
    start = b.request("POST", "/api/session")
    assert start.status_code == 401 and start.headers.get(RESET) == "1" and old_session in start.headers.get(CLOSED, "")
    assert not any(n.startswith("mh_sid_") and v for n, (v, _) in set_cookies(start).items())  # 세션 쿠키를 주지 않음
    put = b.request("PUT", URL, json=OLD)
    assert put.status_code == 401
    assert Tab(browser).request("GET", URL).json()["conditions"] is None  # 아무 탭에서도 되살아나지 않음


def test_unbound_tab_opened_before_any_session_cannot_save_after_reset(browser):
    """세대가 없을 때 열린 탭(none)은 그 뒤 초기화로 생긴 세대에서 쓰지 못한다(BroadcastChannel 없이)."""
    b = Tab(browser)
    b.request("GET", URL)
    assert b.generation not in (None, "none")
    a = Tab(browser)
    a.request("POST", "/api/session")
    a.request("DELETE", "/api/session")
    start = b.request("POST", "/api/session")
    assert start.status_code == 401 and start.headers[RESET] == "1"
    assert b.generation not in (None, "none")  # 데이터를 지운 뒤 새 세대로 바꿈
    # 지운 뒤의 새 시작·저장은 된다(정상 새 대화)
    assert b.request("POST", "/api/session").status_code == 204
    assert b.request("PUT", URL, json=COND).status_code == 204
    assert Tab(browser).request("GET", URL).json()["conditions"]["workLocation"] == "합성역"


def test_delayed_requests_sent_before_reset_are_refused(store, browser):
    """초기화 전에 이전 쿠키·세대로 보낸 시작·저장이 초기화 뒤에 도착해도 세션을 만들거나 쓰지 않는다."""
    a = Tab(browser)
    a.request("POST", "/api/session")
    a.request("PUT", URL, json=OLD)
    jar = dict(browser.cookies.items())  # 초기화 전 쿠키(지연 요청이 실은 값)
    old_gen, old_session = a.generation, a.session
    a.request("DELETE", "/api/session")
    with TestClient(browser.app, base_url="http://testserver") as late:
        late.cookies.update(jar)
        for method, path, body in (("POST", "/api/session", None), ("PUT", URL, OLD), ("POST", "/api/chat", {"query": "합성 질문"})):
            r = late.request(method, path, json=body, headers={G: old_gen, S: old_session})
            assert r.status_code == 401 and r.headers.get(RESET) == "1", (method, path, r.status_code)
        r = late.post("/api/session", headers={G: old_gen})  # 탭에 묶이지 않은 늦은 시작
        assert r.status_code == 401
    assert store.count() == 0
    assert Tab(browser).request("GET", URL).json()["conditions"] is None


def test_new_generation_after_reset_works_normally_and_other_api_untouched(browser):
    a = Tab(browser)
    a.request("POST", "/api/session")
    a.request("DELETE", "/api/session")  # 초기화한 탭은 응답의 새 세대를 쓴다
    r = a.request("POST", "/api/session")
    assert r.status_code == 204 and r.headers.get(RESET) is None
    assert a.request("PUT", URL, json=COND).status_code == 204
    assert a.request("GET", URL).json()["conditions"]["workLocation"] == "합성역"
    health = browser.get("/api/health/live")
    assert G.lower() not in {k.lower() for k in health.headers} and "set-cookie" not in health.headers


def test_tabs_opening_together_are_not_mistaken_for_reset(browser):
    """두 탭이 처음 함께 세션을 시작해도(세대 쿠키 경합) 초기화로 보지 않는다."""
    a, b = Tab(browser), Tab(browser)
    a.request("GET", URL), b.request("GET", URL)
    assert a.request("POST", "/api/session").status_code == 204
    assert b.request("POST", "/api/session").status_code == 204
    assert b.request("PUT", URL, json=COND).status_code == 204 and a.request("GET", URL).json()["conditions"] is not None


def test_idle_expiry_old_tab_cannot_restore(store, browser):
    """30분 미사용 만료 뒤, 만료된 세션에 묶인 탭의 이전 요청으로 새 세션을 시작하거나 저장할 수 없다."""
    a = Tab(browser)
    a.request("POST", "/api/session")
    a.request("PUT", URL, json=OLD)
    old = a.session
    store._clock.advance(30 * 60 + 1)
    start = a.request("POST", "/api/session")
    assert start.status_code == 401 and old in start.headers.get(CLOSED, "")
    assert a.request("PUT", URL, json=OLD).status_code == 401
    assert store.count() == 0
    fresh = Tab(browser)
    assert fresh.request("GET", URL).status_code in (200, 401) and fresh.request("POST", "/api/session").status_code == 204
    assert fresh.request("GET", URL).json()["conditions"] is None


def test_concurrent_stale_writes_racing_a_reset_leave_nothing(store):
    app = create_app(make_settings(), sessions=store)
    with TestClient(app, base_url="http://testserver") as browser:
        a = Tab(browser)
        a.request("POST", "/api/session")
        jar, gen, sid = dict(browser.cookies.items()), a.generation, a.session
        results = []

        def stale_put():
            with TestClient(app, base_url="http://testserver") as other:
                other.cookies.update(jar)
                results.append(other.put(URL, json=OLD, headers={G: gen, S: sid}).status_code)

        threads = [threading.Thread(target=stale_put) for _ in range(12)]
        for t in threads:
            t.start()
        a.request("DELETE", "/api/session")
        for t in threads:
            t.join(10)
        late = [stale_put() for _ in range(3)]  # noqa: F841 - 초기화 뒤 도착분
        assert results[-3:] == [401, 401, 401]
        assert store.count() == 0 and Tab(browser).request("GET", URL).json()["conditions"] is None


@pytest.mark.parametrize("change", ["lost_reset", "retention", "restart", "idle"])
def test_unbound_generation_cannot_be_reused(store, browser, change):
    old = Tab(browser)
    assert old.request("GET", URL).status_code == 200
    jar = dict(browser.cookies)
    if change in ("lost_reset", "retention"):
        assert browser.delete("/api/session").status_code == 204
    if change == "retention":
        store._clock.advance(25 * 60 * 60)
    if change == "idle":
        store._clock.advance(30 * 60 + 1)
    app = create_app(make_settings()) if change == "restart" else browser.app
    for headers in ({G: old.generation}, {}, {G: "none"}):
        with TestClient(app, base_url="http://testserver") as late:
            late.cookies.update(jar)  # 초기화 응답이 늦거나 전달되지 않은 브라우저의 요청
            start = late.post("/api/session", headers=headers)
            assert start.status_code == 401 and start.headers.get(RESET) == "1"
            assert app.state.sessions.count() == 0


def test_reset_between_middleware_and_session_start_refuses_stale_start(monkeypatch, store, browser):
    old = Tab(browser)
    old.request("GET", URL)
    entered, release = threading.Event(), threading.Event()
    start = store.start

    def delayed(*a, **kw):
        entered.set()
        assert release.wait(4)
        return start(*a, **kw)

    monkeypatch.setattr(store, "start", delayed)
    t, box = in_thread(lambda: old.request("POST", "/api/session"))
    try:
        assert entered.wait(4)
        assert browser.delete("/api/session").status_code == 204
    finally:
        release.set()
        t.join(5)
    assert box["value"].status_code == 401 and store.count() == 0


def test_condition_write_requires_both_generation_cookie_and_header(browser):
    tab = Tab(browser)
    assert tab.request("POST", "/api/session").status_code == 204
    assert browser.put(URL, json=OLD).status_code == 401
    with TestClient(browser.app, base_url="http://testserver") as missing_cookie:
        missing_cookie.cookies.update({k: v for k, v in browser.cookies.items() if k.startswith("mh_sid_")})
        assert missing_cookie.put(URL, json=OLD, headers={G: tab.generation}).status_code == 401
    assert tab.request("GET", URL).json()["conditions"] is None
    assert tab.request("PUT", URL, json=COND).status_code == 204


def test_spawned_worker_cannot_start_separate_session_store(monkeypatch):
    monkeypatch.setattr("multiprocessing.parent_process", object)
    with pytest.raises(RuntimeError, match="require one worker"):
        with TestClient(create_app(make_settings())):
            pytest.fail("spawned worker started")


def test_generation_cookie_is_minimal_and_not_persistent(store, browser):
    assert "set-cookie" not in browser.get(URL).headers  # 세션 없는 조회에는 쿠키 없음
    r = browser.post("/api/session")
    [(name, (value, header))] = [(n, v) for n, v in set_cookies(r).items() if n.startswith("mh_gen_")]
    low = header.lower()
    assert "httponly" in low and "samesite=lax" in low and "path=/api" in low and "max-age" not in low and "expires" not in low
    assert r.headers[G] != value and len(r.headers[G]) == 32  # 탭에는 해시만
    browser.delete("/api/session")
    assert value not in store._revoked_gens and all(len(k) == 32 for k in store._revoked_gens)  # 원래 값은 남기지 않음
    assert name == "mh_gen_" + r.headers[G][:16]


# ── H7: 외부 AI 취소·제한 시간 ───────────────────────────────────

def test_cancel_before_send_sends_nothing_and_uses_no_quota(provider_server):
    class Quota:
        n = 0

        def acquire(self):
            type(self).n += 1

    provider = make(provider_server, quota=Quota())
    scope = CallScope(time.monotonic() + 10)
    scope.cancel("cancelled")
    with pytest.raises(AIError) as caught:
        call(provider, scope)
    assert caught.value.kind == "cancelled" and Provider.received == [] and provider.usage.requests == 0 and Quota.n == 0


def test_cancel_during_quota_reservation_releases_unused_slot(provider_server, stalled_dns):
    stalled_dns["release"].set()
    entered, release, refunded = threading.Event(), threading.Event(), threading.Event()

    class Quota:
        def reserve(self):
            entered.set()
            assert release.wait(4)
            return refunded.set

    provider = make(provider_server, quota=Quota())
    scope = CallScope(time.monotonic() + 10)
    t, box = in_thread(lambda: call(provider, scope))
    try:
        assert entered.wait(4)
        scope.cancel("cancelled")
        t.join(2)
        assert not t.is_alive() and box["error"].kind == "cancelled" and provider.pool.running == 1
    finally:
        release.set()
    assert refunded.wait(2) and Provider.received == [] and provider.usage.requests == 0


def test_dns_stall_honours_short_deadline_and_keeps_slot_until_really_done(provider_server, stalled_dns):
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 0.3)
    started = time.monotonic()
    with pytest.raises(AIError) as caught:
        call(provider, scope, deadline=0.3)
    took = time.monotonic() - started
    assert caught.value.kind == "timeout" and took < 0.6
    assert provider.pool.running == 1  # 끝나지 않은 작업은 자리를 조기에 반환하지 않는다
    stalled_dns["release"].set()
    for _ in range(50):
        if provider.pool.running == 0:
            break
        time.sleep(0.05)
    time.sleep(0.2)
    assert provider.pool.running == 0 and Provider.received == [] and provider.usage.requests == 0


def test_reset_does_not_wait_for_a_slow_transmit_check(provider_server, stalled_dns):
    """전송 확인(세션·문서 확인)이 늦어도 세션 초기화(cancel wait=True)는 기다리지 않고, 확인 뒤에도 보내지 않는다."""
    stalled_dns["release"].set()
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 10)
    entered = threading.Event()
    from contextlib import contextmanager

    @contextmanager
    def slow_check():
        entered.set()
        time.sleep(1.0)
        yield

    t, box = in_thread(lambda: call(provider, scope, slow_check))
    assert entered.wait(5)
    started = time.monotonic()
    scope.cancel("cancelled")
    assert time.monotonic() - started < 0.1
    t.join(5)
    time.sleep(0.1)
    assert box["error"].kind == "cancelled" and Provider.received == [] and provider.usage.requests == 0


@pytest.fixture
def stalled_reader():
    """연결은 받지만 읽지 않는 합성 서버(첫 쓰기가 소켓 버퍼에서 멈춘다)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    conns = []
    stop = threading.Event()

    def accept():
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                conns.append(conn)
            except OSError:
                continue

    threading.Thread(target=accept, daemon=True).start()
    yield server.getsockname()[1]
    stop.set()
    for c in conns:
        c.close()
    server.close()


def _big_call(provider, scope, deadline):
    return provider.complete_json(
        purpose="intent", model="m", messages=[{"role": "user", "content": "가" * 1_000_000}], schema={}, max_tokens=5,
        deadline=time.monotonic() + deadline, scope=scope,
    )


def test_stalled_first_write_is_cut_on_reset_and_on_deadline(stalled_reader, monkeypatch):
    from pydantic import SecretStr

    from app.ai import GroqProvider
    # 이 시험은 소켓 쓰기 정체를 재현한다. 대형 합성 본문의 번호 검사 비용은 제한 시간 측정에서 제외한다.
    monkeypatch.setattr("app.ai.outbound_has_sensitive", lambda messages: False)
    provider = GroqProvider(SecretStr("synthetic-key"), base_url=f"http://127.0.0.1:{stalled_reader}/v1")
    # ① 세션 초기화: 멈춘 쓰기를 연결 닫기로 끊고 오래 기다리지 않는다
    scope = CallScope(time.monotonic() + 20)
    t, box = in_thread(lambda: _big_call(provider, scope, 20))
    for _ in range(300):  # 큰 본문 준비(민감정보 검사·직렬화)가 끝나고 첫 쓰기가 나갈 때까지
        if provider.usage.requests == 1:
            break
        time.sleep(0.05)
    time.sleep(0.5)  # 머리글(첫 쓰기)은 나가고 본문 쓰기가 상대가 읽지 않아 멈춘 상태
    assert t.is_alive() and provider.usage.requests == 1
    started = time.monotonic()
    scope.cancel("cancelled")
    waited = time.monotonic() - started
    t.join(5)
    assert waited <= CANCEL_WAIT_S + 0.3 and not t.is_alive() and box["error"].kind == "cancelled"
    # ② 요청 마감: 쓰기가 멈춰 있어도 마감에 맞춰 돌아온다(본문 준비 시간과 무관하게 마감 기준으로 잰다)
    provider = GroqProvider(SecretStr("synthetic-key"), base_url=f"http://127.0.0.1:{stalled_reader}/v1")
    scope = CallScope(time.monotonic() + 6.0)
    t, box = in_thread(lambda: _big_call(provider, scope, 6.0))
    t.join(10)
    late = time.monotonic() - scope.deadline
    assert not t.is_alive() and box["error"].kind == "timeout" and late < 0.6, late
    assert provider.usage.requests == 1  # 멈춘 시도 1회만(마감 뒤 재시도 없음)


def test_cancelled_request_is_not_retried(provider_server, stalled_dns):
    stalled_dns["release"].set()
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 10)

    class Slow(Provider):
        pass

    t, box = in_thread(lambda: call(provider, scope))
    time.sleep(0.05)
    scope.cancel("cancelled")
    t.join(5)
    time.sleep(0.3)
    assert len(Provider.received) <= 1 and provider.usage.requests <= 1
    assert "error" in box or "value" in box  # 취소 전 완료도 허용(늦은 결과는 아래 경로에서 버린다)


# ── 이미지 분석 세션 취소 ─────────────────────────────────────────

class HoldingVLM:
    """취소를 볼 때까지(또는 release) 결과를 미루는 합성 VLM. honour=False면 취소를 무시하고 늦게 결과를 돌려준다."""
    zero_retention_confirmed = True

    def __init__(self, honour=True):
        self.calls, self.entered, self.release, self.honour = 0, threading.Event(), threading.Event(), honour

    def analyze(self, *, prompt, payload, image, schema, timeout, scope):
        self.calls += 1
        self.entered.set()
        while not self.release.wait(0.02):
            if self.honour and scope.reason is not None:
                scope.check()
        return NOTICE


class WipeRedactor:
    reliable = True

    def __init__(self):
        self.copies = []

    def redact(self, image, deadline):
        data = bytearray(b"REDACTED-SYNTHETIC-COPY")
        self.copies.append(data)
        return Redaction(OutboundImage(image.format, image.width, image.height, data, 0), tuple(OCR), 0)


def image_client(vlm, redactor=None, store=None):
    app = create_app(make_settings(image_analysis_enabled=True), image_provider=vlm, image_redactor=redactor or WipeRedactor(),
                     sessions=store or SessionStore(30 * 60))
    return TestClient(app, base_url="http://testserver")


def post_image(tab: Tab, conversation=None):
    body, ctype = multipart([("image", "upload.png", "image/png", png()), ("query", None, None, "합성 안내문 기한".encode())])
    headers = {"Content-Type": ctype} | ({CONV: conversation} if conversation else {})
    return tab.request("POST", "/api/chat/image", content=body, headers=headers)


CID = "SyntheticConversation01"


@pytest.mark.parametrize("honour", [True, False])
def test_new_conversation_cancels_running_image_analysis(honour):
    vlm, redactor = HoldingVLM(honour), WipeRedactor()
    with image_client(vlm, redactor) as c:
        tab = Tab(c)
        tab.request("POST", "/api/session")
        t, box = in_thread(lambda: post_image(tab, CID))
        assert vlm.entered.wait(5)
        started = time.monotonic()
        assert tab.request("POST", "/api/chat/conversation/reset", json={"conversationId": CID}).status_code == 204
        t.join(5)
        took = time.monotonic() - started
        vlm.release.set()
        r = box["value"]
        assert r.status_code == 409 and r.json()["code"] == "CANCELLED" and took < 1.0  # 늦은 결과를 돌려주지 않음
        time.sleep(0.2)
        assert vlm.calls == 1  # 재시도·후속 전송 없음
        assert all(not any(copy) for copy in redactor.copies)  # 외부 전송용 사본 정리
        again = post_image(tab, CID)  # 초기화한 대화 식별자의 요청은 다시 시작하지 못한다
        assert again.status_code == 409 and vlm.calls == 1


def test_session_end_and_idle_expiry_cancel_image_analysis():
    for how in ("end", "idle"):
        clock = FakeClock()
        store = SessionStore(30 * 60, clock=clock)
        vlm = HoldingVLM()
        with image_client(vlm, store=store) as c:
            tab = Tab(c)
            tab.request("POST", "/api/session")
            sid = tab.session
            t, box = in_thread(lambda: post_image(tab, CID))
            assert vlm.entered.wait(5)
            if how == "end":
                Tab(c).request("DELETE", "/api/session")
            else:
                clock.advance(30 * 60 + 1)
                store.sweep()  # 정리 작업이 만료 시각에 깨어난 것과 같다
            t.join(5)
            vlm.release.set()
            r = box["value"]
            assert r.status_code == 401 and sid in r.headers.get(CLOSED, ""), (how, r.status_code)
            assert vlm.calls == 1


def test_late_result_after_reset_is_discarded_even_if_provider_finished():
    """제공자가 결과를 이미 만든 뒤(취소를 못 본 채) 대화가 초기화되면, 그 결과는 새 대화에 보이지 않는다."""
    holder = {}

    class ResettingVLM:
        zero_retention_confirmed = True
        calls = 0

        def analyze(self, **kwargs):
            type(self).calls += 1
            holder["store"].reset_conversation(holder["tokens"], CID)  # 결과를 돌려주기 직전에 초기화가 일어남
            return NOTICE

    store = SessionStore(30 * 60)
    holder["store"] = store
    with image_client(ResettingVLM(), store=store) as c:
        tab = Tab(c)
        tab.request("POST", "/api/session")
        holder["tokens"] = [v for k, v in c.cookies.items() if k.startswith("mh_sid_")]
        r = post_image(tab, CID)
        assert r.status_code == 409 and "notice" not in r.json() and ResettingVLM.calls == 1


def test_image_for_ended_session_or_bad_conversation_is_not_analyzed():
    vlm = HoldingVLM()
    vlm.release.set()
    with image_client(vlm) as c:
        tab = Tab(c)
        tab.request("POST", "/api/session")
        Tab(c).request("DELETE", "/api/session")
        assert post_image(tab, CID).status_code == 401 and vlm.calls == 0  # 묶인 세션이 끝남(+초기화 세대)
        fresh = Tab(c)
        fresh.request("GET", URL)
        assert fresh.request("POST", "/api/session").status_code == 204
        assert post_image(fresh, "bad id!").status_code == 400 and vlm.calls == 0


def test_normal_image_analysis_with_session_still_works():
    vlm = HoldingVLM()
    vlm.release.set()
    redactor = WipeRedactor()
    with image_client(vlm, redactor) as c:
        tab = Tab(c)
        tab.request("POST", "/api/session")
        assert post_image(tab).status_code == 400 and vlm.calls == 0
        r = post_image(tab, CID)
        assert r.status_code == 200 and r.json()["imageType"] == "notice" and r.headers[S] == tab.session
        assert all(not any(copy) for copy in redactor.copies)
        c.cookies.clear()
        fresh = Tab(c)
        fresh.request("GET", URL)
        assert post_image(fresh, CID).status_code == 401 and vlm.calls == 1


def test_reset_during_image_redaction_wipes_copy_and_prevents_provider_call():
    entered, release, produced = threading.Event(), threading.Event(), threading.Event()
    vlm = HoldingVLM()

    class SlowRedactor(WipeRedactor):
        def redact(self, image, deadline):
            entered.set()
            assert release.wait(4)
            result = super().redact(image, deadline)
            produced.set()
            return result

    redactor = SlowRedactor()
    with image_client(vlm, redactor) as c:
        tab = Tab(c)
        assert tab.request("POST", "/api/session").status_code == 204
        t, box = in_thread(lambda: post_image(tab, CID))
        try:
            assert entered.wait(4)
            assert tab.request("POST", "/api/chat/conversation/reset", json={"conversationId": CID}).status_code == 204
            t.join(2)
            assert not t.is_alive() and box["value"].status_code == 409
        finally:
            release.set()
        assert produced.wait(2)
        for _ in range(100):
            if not any(redactor.copies[0]):
                break
            time.sleep(0.01)
        assert not any(redactor.copies[0]) and vlm.calls == 0


def test_old_conversation_does_not_reopen_at_retirement_limit():
    from app.sessions import MAX_RETIRED_CONVERSATIONS

    vlm = HoldingVLM()
    vlm.release.set()
    with image_client(vlm) as client:
        tab = Tab(client)
        assert tab.request("POST", "/api/session").status_code == 204
        assert tab.request("PUT", URL, json=COND).status_code == 204
        for i in range(MAX_RETIRED_CONVERSATIONS + 1):
            assert tab.request("POST", "/api/chat/conversation/reset", json={"conversationId": f"Conversation_{i:04}"}).status_code == 204
        assert post_image(tab, "Conversation_0000").status_code == 409 and vlm.calls == 0
        assert tab.request("GET", URL).json()["conditions"] is not None
        assert tab.request("DELETE", "/api/session").status_code == 204
        assert tab.request("POST", "/api/session").status_code == 204
        assert post_image(tab, CID).status_code == 200 and vlm.calls == 1


def test_new_conversation_cancels_stalled_image_upload():
    import asyncio

    import httpx

    async def exercise():
        arrived = asyncio.Event()
        provider = HoldingVLM()
        client = image_client(provider)

        async def stalled_body():
            yield b"partial-synthetic"
            arrived.set()
            await asyncio.Future()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url="http://testserver") as api:
            started = await api.post("/api/session")
            headers = {G: started.headers[G], S: started.headers[S], CONV: CID}
            upload = asyncio.create_task(api.post("/api/chat/image", content=stalled_body(), headers=headers))
            try:
                await asyncio.wait_for(arrived.wait(), 2)
                response = await api.post("/api/chat/conversation/reset", json={"conversationId": CID}, headers=headers)
                assert response.status_code == 204
                assert (await asyncio.wait_for(upload, 2)).status_code == 409 and provider.calls == 0
            finally:
                upload.cancel()

    asyncio.run(exercise())
