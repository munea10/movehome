"""실제 전송 경계(H3·H5·H7, Codex 3차 재현). 로컬 합성 제공자(HTTP 서버)가 실제로 받은 요청을 관찰한다.

DNS 조회를 합성으로 멈춘 동안 세션 종료·문서 철회·시간 초과가 일어나면, DNS가 풀린 뒤에도 요청은 처음부터 나가지 않아야 한다.
"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import SecretStr

from app.ai import AIError, GroqProvider
from app.cancel import CallScope

HOST = "stall.test"


class Provider(BaseHTTPRequestHandler):
    received: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        type(self).received.append(json.loads(body))
        reply = json.dumps({"choices": [{"message": {"content": json.dumps({"intent": "settlement", "search_query": "q"})}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass


@pytest.fixture
def provider_server():
    Provider.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def stalled_dns(monkeypatch):
    """HOST의 이름 풀이를 release될 때까지 멈춘다(취소할 수 없는 동기 대기)."""
    real = socket.getaddrinfo
    state = {"waiting": threading.Event(), "release": threading.Event()}

    def fake(host, port, *args, **kwargs):
        if host == HOST:
            state["waiting"].set()
            state["release"].wait(10)
            return real("127.0.0.1", port, *args, **kwargs)
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return state


def make(server, **options):
    return GroqProvider(SecretStr("synthetic-key"), base_url=f"http://{HOST}:{server.server_port}/v1", **options)


def call(provider, scope=None, transmit=None, deadline=10.0):
    return provider.complete_json(
        purpose="intent", model="m", messages=[{"role": "user", "content": "합성 질문"}], schema={}, max_tokens=5,
        deadline=time.monotonic() + deadline, scope=scope, transmit=transmit,
    )


def in_thread(fn):
    box = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def test_normal_call_reaches_provider(provider_server, stalled_dns):
    stalled_dns["release"].set()
    assert call(make(provider_server)) == {"intent": "settlement", "search_query": "q"}
    assert len(Provider.received) == 1


def test_session_end_during_dns_wait_sends_nothing(provider_server, stalled_dns):
    """Codex 재현: DNS를 멈춘 동안 세션을 끝내고(204) 다시 풀면 제공자가 이전 대화를 처음 받았다."""
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 10)
    t, box = in_thread(lambda: call(provider, scope))
    assert stalled_dns["waiting"].wait(5)
    scope.cancel("cancelled")  # 세션 종료(SessionStore._close_locked가 하는 일)
    stalled_dns["release"].set()
    t.join(5)
    time.sleep(0.3)  # 늦은 전송이 있다면 도착할 시간
    assert isinstance(box.get("error"), AIError) and box["error"].kind == "cancelled"
    assert Provider.received == []


def test_document_withdrawn_during_dns_wait_sends_nothing(provider_server, stalled_dns):
    from contextlib import contextmanager
    provider = make(provider_server)
    valid = {"ok": True}

    @contextmanager
    def documents_still_valid():
        if not valid["ok"]:
            raise RuntimeError("문서 철회")
        yield

    t, box = in_thread(lambda: call(provider, CallScope(time.monotonic() + 10), documents_still_valid))
    assert stalled_dns["waiting"].wait(5)
    valid["ok"] = False  # 생성에 쓸 문서 철회
    stalled_dns["release"].set()
    t.join(5)
    time.sleep(0.3)
    assert isinstance(box.get("error"), AIError) and box["error"].kind == "stale"
    assert Provider.received == []


def test_timeout_during_dns_wait_returns_on_time_and_never_sends(provider_server, stalled_dns, monkeypatch):
    monkeypatch.setattr("app.ai.CALL_TIMEOUT_S", 0.15)
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 0.19)
    started = time.monotonic()
    with pytest.raises(AIError) as caught:
        call(provider, scope, deadline=0.19)
    took = time.monotonic() - started
    stalled_dns["release"].set()
    time.sleep(0.3)
    assert caught.value.kind == "timeout" and took < 0.35  # 0.19초 마감(스케줄링 오차만 허용)
    assert Provider.received == []


def test_transmit_gate_orders_cancel_after_first_write(provider_server, stalled_dns):
    """세션 종료(wait=True)는 확인 단계를 기다리지 않는다(H7 5차, 이전에는 확인이 끝날 때까지 기다렸다).
    확인 도중에 들어온 취소는 확인 뒤 쓰기 직전에 보이므로 보내지 않는다('취소 → 쓰지 않음' 또는 '쓰기 → 취소'만 남는다)."""
    stalled_dns["release"].set()
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 10)
    entered = threading.Event()
    from contextlib import contextmanager

    @contextmanager
    def slow_gate():
        entered.set()
        time.sleep(0.2)
        yield

    t, box = in_thread(lambda: call(provider, scope, slow_gate))
    assert entered.wait(5)
    started = time.monotonic()
    scope.cancel("cancelled")  # 확인 중이므로 기다리지 않는다
    waited = time.monotonic() - started
    t.join(5)
    time.sleep(0.2)
    assert Provider.received == [] and waited < 0.05 and provider.usage.requests == 0
    assert box["error"].kind == "cancelled"


def test_deadline_cancel_does_not_wait_for_confirmation_and_blocks_later_send(provider_server, stalled_dns):
    """H7 4차: 요청 마감(wait=False)은 확인 잠금을 기다리지 않고, 확인이 끝난 뒤에도 보내지 않는다."""
    stalled_dns["release"].set()
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 10)
    entered = threading.Event()
    from contextlib import contextmanager

    @contextmanager
    def slow_gate():
        entered.set()
        time.sleep(0.75)
        yield

    t, box = in_thread(lambda: call(provider, scope, slow_gate))
    assert entered.wait(5)
    started = time.monotonic()
    scope.cancel("timeout", wait=False)
    waited = time.monotonic() - started
    t.join(5)
    time.sleep(0.2)
    assert waited < 0.05 and Provider.received == [] and provider.usage.requests == 0
    assert box["error"].kind == "timeout"


def test_cancel_from_thread_holding_the_boundary_does_not_deadlock():
    """경계 안의 확인(세션 조회)이 같은 요청을 취소하게 되는 경우(예: 그 순간 세션 만료 정리)에도 스스로를 기다리지 않는다."""
    scope = CallScope(time.monotonic() + 10)
    box = {}

    def run():
        try:
            with scope.transmit():
                scope.cancel("cancelled")  # 같은 스레드
                scope.ready()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(2)
    assert not t.is_alive() and getattr(box.get("error"), "reason", None) == "cancelled"


def test_repeated_cancellations_do_not_leak_workers(provider_server, stalled_dns):
    provider = make(provider_server, max_parallel=3)
    for _ in range(3):
        scope = CallScope(time.monotonic() + 10)
        t, box = in_thread(lambda scope=scope: call(provider, scope))
        time.sleep(0.05)
        scope.cancel("cancelled")
        t.join(5)
    assert provider.pool.running <= 3
    stalled_dns["release"].set()
    deadline = time.monotonic() + 5
    while provider.pool.running and time.monotonic() < deadline:
        time.sleep(0.02)
    assert provider.pool.running == 0 and Provider.received == []
    assert call(provider) == {"intent": "settlement", "search_query": "q"}  # 정상 요청은 다시 된다


def test_pool_full_rejects_without_new_threads(provider_server, stalled_dns, monkeypatch):
    monkeypatch.setattr("app.ai.CALL_TIMEOUT_S", 0.1)
    provider = make(provider_server, max_parallel=2)
    before = threading.active_count()
    kinds = []
    for _ in range(6):
        try:
            call(provider, CallScope(time.monotonic() + 0.3), deadline=0.3)
        except AIError as exc:
            kinds.append(exc.kind)
    assert provider.pool.running == 2 and threading.active_count() - before <= 3
    assert "unavailable" in kinds
    stalled_dns["release"].set()


@pytest.mark.parametrize("scoped", [True, False])
def test_attempt_abandoned_by_per_call_timeout_never_sends_later(provider_server, stalled_dns, monkeypatch, scoped):
    """정상 설정(개별 15초 < 전체 30초)의 축소판: 요청 전체는 아직 살아 있는데 시도 하나가 개별 제한으로 포기됐다.
    DNS가 풀린 뒤 포기한 시도(1차·재시도)가 늦게 보내지면 같은 요청이 두 번 나가고, 포기 뒤에 처음 전송된다.
    (이전에는 요청 전체 scope만 확인해 3차 전체 실행에서 간헐적으로 2건이 도착했다.)"""
    monkeypatch.setattr("app.ai.CALL_TIMEOUT_S", 0.15)
    provider = make(provider_server)
    scope = CallScope(time.monotonic() + 5.0) if scoped else None
    with pytest.raises(AIError) as caught:
        call(provider, scope, deadline=5.0)
    assert caught.value.kind == "timeout"
    stalled_dns["release"].set()
    time.sleep(0.5)
    assert scope is None or scope.reason is None  # 요청 전체는 아직 유효했다(시도만 포기)
    assert Provider.received == []
    assert provider.usage.requests == 0  # 실제로 보낸 요청만 센다
