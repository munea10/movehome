"""Groq 제공자 어댑터(AI-REQ-02, NFR-002·005·006). 가짜 전송 계층만 쓰며 외부로 나가지 않는다."""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from pydantic import SecretStr

from app.ai import AIError, AIService, ContextDoc, ContextUnit, GroqProvider, HistoryTurn, _valid_answer, _valid_intent

KEY = "gsk_synthetic_key_for_test"


def reply(content, status=200, headers=None, finish="stop"):
    if status != 200:
        return httpx.Response(status, json=content if isinstance(content, dict) else {"error": {"message": content}}, headers=headers)
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": {"prompt_tokens": 11, "completion_tokens": 3}})


class Server:
    def __init__(self, *actions):
        self.actions = list(actions)
        self.requests = []
        self.now = 100.0
        self.slept = []

    def __call__(self, request):
        self.requests.append(request)
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        if callable(action):
            return action(self)
        return action

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def provider(self, **options):
        return GroqProvider(SecretStr(KEY), base_url="https://ai.test/v1", transport=httpx.MockTransport(self), clock=lambda: self.now, sleep=self.sleep, **options)


def call(provider, server, deadline=30.0, **extra):
    return provider.complete_json(
        purpose="intent", model="m", messages=[{"role": "user", "content": "합성 질문 비밀"}], schema={"type": "object"}, max_tokens=50, deadline=server.now + deadline, **extra,
    )


OK = {"a": 1}


def test_request_shape_and_usage():
    server = Server(reply(OK))
    provider = server.provider()
    assert call(provider, server) == OK
    [request] = server.requests
    body = json.loads(request.content)
    assert str(request.url) == "https://ai.test/v1/chat/completions" and request.headers["authorization"] == f"Bearer {KEY}"
    assert body["response_format"]["json_schema"]["strict"] is True and body["reasoning_effort"] == "none" and body["reasoning_format"] == "hidden"
    assert body["temperature"] == 0 and body["max_completion_tokens"] == 50 and "stream" not in body and "store" not in body
    assert 14 <= request.extensions["timeout"]["read"] <= 15
    assert (provider.usage.requests, provider.usage.prompt_tokens, provider.usage.completion_tokens) == (1, 11, 3)


def test_reasoning_params_follow_model_family():
    from app.ai import reasoning_params
    assert reasoning_params("openai/gpt-oss-20b", "low") == {"reasoning_effort": "low", "include_reasoning": False}
    assert reasoning_params("openai/gpt-oss-20b", "none") == {"reasoning_effort": "low", "include_reasoning": False}
    assert reasoning_params("qwen/qwen3.8-27b", "none") == {"reasoning_effort": "none", "reasoning_format": "hidden"}
    assert reasoning_params("openai/gpt-oss-20b", None) == {}


def test_reasoning_options_can_be_turned_off_for_other_models():
    server = Server(reply(OK))
    call(server.provider(reasoning_effort=None), server)
    assert "reasoning_effort" not in json.loads(server.requests[0].content)


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("x"), httpx.ConnectTimeout("x"), httpx.ConnectError("x"), reply("e", 500), reply("e", 503), reply("깨진 JSON"), reply("[1]"), reply(OK, finish="length"),
                                     reply({"error": {"code": "json_validate_failed"}}, 400), httpx.Response(200, text="<html>"), httpx.Response(200, json={"choices": []})])
def test_temporary_failure_is_retried_once(failure):
    server = Server(failure, reply(OK))
    assert call(server.provider(), server) == OK and len(server.requests) == 2


@pytest.mark.parametrize(
    ("failure", "kind"),
    [(httpx.ReadTimeout("x"), "timeout"), (httpx.ConnectError("x"), "unavailable"), (reply("e", 502), "unavailable"), (reply("깨진 JSON"), "bad_response")],
)
def test_second_failure_is_reported(failure, kind):
    server = Server(failure, failure, reply(OK))
    with pytest.raises(AIError) as caught:
        call(server.provider(), server)
    assert caught.value.kind == kind and len(server.requests) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
def test_permanent_errors_are_not_retried(status):
    server = Server(reply("e", status), reply(OK))
    with pytest.raises(AIError) as caught:
        call(server.provider(), server)
    assert caught.value.kind == "auth" and len(server.requests) == 1


def test_redirect_is_not_followed_with_key():
    server = Server(httpx.Response(302, headers={"location": "https://evil.test/"}), reply(OK))
    with pytest.raises(AIError):
        call(server.provider(), server)
    assert len(server.requests) == 1


def test_short_retry_after_is_waited_once():
    server = Server(reply("e", 429, {"retry-after": "2"}), reply(OK))
    assert call(server.provider(), server) == OK and server.slept == [2.0]


@pytest.mark.parametrize("header", ["30", "3600", "bad", None])
def test_long_or_unknown_retry_after_fails_fast_and_blocks_new_calls(header):
    server = Server(reply("e", 429, {"retry-after": header} if header else {}), reply(OK))
    provider = server.provider()
    with pytest.raises(AIError) as caught:
        call(provider, server)
    assert caught.value.kind == "rate_limited" and server.slept == []
    with pytest.raises(AIError):  # 한도가 풀릴 때까지 외부로 보내지 않는다.
        call(provider, server)
    assert len(server.requests) == 1 and provider.usage.rate_limited == 1
    server.now += 3601
    assert call(provider, server) == OK


def test_deadline_limits_timeout_and_retry():
    def slow(server):
        server.now += 8
        raise httpx.ReadTimeout("x")
    server = Server(slow, slow)
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, deadline=10)
    assert caught.value.kind == "timeout" and [round(r.extensions["timeout"]["read"]) for r in server.requests] == [10, 2]
    assert server.now <= 100 + 16

    server = Server(reply(OK))
    with pytest.raises(AIError):
        call(server.provider(), server, deadline=0)
    assert server.requests == []


def test_response_after_deadline_is_discarded():
    def late(server):
        server.now += 20
        return reply(OK)
    server = Server(late, reply(OK))
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, deadline=15)
    assert caught.value.kind == "timeout" and len(server.requests) == 1


@pytest.mark.parametrize("failure", [httpx.ConnectError(f"key {KEY}"), reply(f"잘못된 키 {KEY} 합성 질문 비밀", 401), reply("합성 질문 비밀", 500), reply("합성 질문 비밀 깨진")])
def test_key_and_content_never_appear_in_logs_or_errors(caplog, failure):
    caplog.set_level(logging.DEBUG)
    server = Server(failure, failure)
    provider = server.provider()
    with pytest.raises(AIError) as caught:
        call(provider, server)
    seen, exc = [repr(provider), caplog.text], caught.value
    while exc is not None:
        seen.append(repr(exc))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    for text in seen:
        assert KEY not in text and "합성 질문 비밀" not in text


def test_key_with_newline_fails_safely():
    server = Server(reply(OK))
    provider = server.provider()
    provider._key = SecretStr("bad\nkey")
    with pytest.raises(AIError) as caught:
        call(provider, server)
    assert caught.value.kind == "auth" and caught.value.__context__ is None and server.requests == []


# ── 스키마 검증 실패도 재시도 1회 안에서(H7) ───────────────────

def test_schema_invalid_200_is_retried_within_single_retry():
    server = Server(reply({"intent": "hack", "search_query": ""}), reply({"intent": "settlement", "search_query": "q"}))
    assert call(server.provider(), server, validate=_valid_intent) == {"intent": "settlement", "search_query": "q"}
    assert len(server.requests) == 2


def test_schema_invalid_twice_is_bad_response_after_two_requests():
    bad = {"intent": "settlement", "search_query": 1}
    server = Server(reply(bad), reply(bad), reply(OK))
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, validate=_valid_intent)
    assert caught.value.kind == "bad_response" and len(server.requests) == 2


def test_auth_error_after_invalid_schema_is_not_retried_again():
    server = Server(reply({"intent": "x"}), reply("e", 401), reply(OK))
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, validate=_valid_intent)
    assert caught.value.kind == "auth" and len(server.requests) == 2


def test_default_transport_has_no_hidden_retries():
    """SDK나 전송 계층이 몰래 재시도하지 않는다(재시도는 complete_json의 1회뿐)."""
    assert httpx.HTTPTransport()._pool._retries == 0


# ── 실제 경과 시간 제한: 로컬의 느린 HTTP 서버(H7) ──────────────────

class Slow(BaseHTTPRequestHandler):
    mode = "silent"
    hits = 0

    def do_POST(self):
        type(self).hits += 1
        self.rfile.read(int(self.headers["content-length"]))
        if self.mode == "silent":
            time.sleep(4)
            return
        # 머리글을 보낸 뒤 본문을 조금씩 흘려 보낸다(읽기 제한 시간은 조각마다 다시 시작되므로 그것만으로는 막지 못한다).
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", "1000")
        self.end_headers()
        try:
            for _ in range(20):
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.2)
        except OSError:
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def slow_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Slow.hits = 0
    yield server
    server.shutdown()


@pytest.mark.parametrize("mode", ["silent", "trickle"])
def test_wall_clock_limit_with_slow_local_server(slow_server, mode, monkeypatch):
    monkeypatch.setattr(Slow, "mode", mode)
    monkeypatch.setattr("app.ai.CALL_TIMEOUT_S", 0.6)
    provider = GroqProvider(SecretStr(KEY), base_url=f"http://127.0.0.1:{slow_server.server_port}/v1")
    started = time.monotonic()
    with pytest.raises(AIError) as caught:
        provider.complete_json(purpose="intent", model="m", messages=[], schema={}, max_tokens=5, deadline=time.monotonic() + 10)
    took = time.monotonic() - started
    assert caught.value.kind == "timeout" and Slow.hits == 2  # 호출당 0.6초, 재시도 1회
    # 구조적 실패(서버가 멈춘 4초를 기다림)와 부하에 따른 실행 오차를 구분한다: 0.6초×2회 + 여유, 4초보다 충분히 작게.
    assert took < 3.5 and provider.usage.prompt_tokens == 0  # 늦은 응답은 반영하지 않는다.


def test_overall_deadline_with_slow_local_server(slow_server):
    provider = GroqProvider(SecretStr(KEY), base_url=f"http://127.0.0.1:{slow_server.server_port}/v1")
    started = time.monotonic()
    with pytest.raises(AIError):
        provider.complete_json(purpose="intent", model="m", messages=[], schema={}, max_tokens=5, deadline=time.monotonic() + 1.0)
    assert time.monotonic() - started < 3.0 and Slow.hits == 1  # 남은 시간이 없으면 재시도하지 않는다.


# ── AIService 응답 검증 ───────────────────────────────────────

class Fixed:
    def __init__(self, value):
        self.value = value

    def complete_json(self, **kwargs):
        kwargs.setdefault("validate", lambda _: True)
        self.kwargs = kwargs
        if not kwargs["validate"](self.value):  # 실제 제공자처럼 검증한다.
            raise AIError("bad_response")
        return self.value


@pytest.mark.parametrize("value", [{}, {"answerable": "true", "units": []}, {"answerable": True, "units": None}, {"answerable": True, "units": [1]},
                                   {"answerable": True, "units": [True]}, {"answerable": True, "units": "1-1"}, {"answerable": True, "quotes": [{"doc": 1, "text": "자유 문장"}]}])
def test_bad_answer_shape_is_rejected(value):
    """답변은 인용 단위 ID 목록만 받는다. 예전 형식(원문 구절)·자유 문장은 받지 않는다."""
    assert not _valid_answer(value)
    service = AIService(Fixed(value), intent_model="a", text_model="b")
    with pytest.raises(AIError):
        service.answer("q", [], [ContextDoc(1, "전국", "t", None, (ContextUnit("1-1", None, None, "x"),))], 10.0)


def test_models_come_from_settings():
    fixed = Fixed({"intent": "other", "search_query": ""})
    AIService(fixed, intent_model="model-a", text_model="model-b").classify("q", [HistoryTurn("이전", "답")], 10.0)
    assert fixed.kwargs["model"] == "model-a"
    fixed.value = {"answerable": True, "units": ["1-1", "1-2", "1-1", "1-3", "1-4"]}
    draft = AIService(fixed, intent_model="model-a", text_model="model-b").answer("q", [], [], 10.0)
    assert fixed.kwargs["model"] == "model-b" and draft.units == ("1-1", "1-2", "1-3")


def test_answer_payload_groups_units_by_section():
    fixed = Fixed({"answerable": False, "units": []})
    doc = ContextDoc(1, "동래구", "t", None, (ContextUnit("1-1", "수수료", "(단위:천원)", "냉장고 30"), ContextUnit("1-2", "수수료", "(단위:천원)", "세탁기 6")))
    AIService(fixed, intent_model="a", text_model="b").answer("q", [], [doc], 10.0)
    payload = json.loads(fixed.kwargs["messages"][1]["content"])
    assert payload["documents"][0]["sections"] == [{"heading": "수수료", "note": "(단위:천원)", "units": [{"id": "1-1", "text": "냉장고 30"}, {"id": "1-2", "text": "세탁기 6"}]}]


def test_messages_are_masked_at_provider_boundary():
    fixed = Fixed({"intent": "other", "search_query": ""})
    AIService(fixed, intent_model="a", text_model="b").classify("제 번호 010 . 1234 . 5678", [HistoryTurn("계좌 110.123.456789", "주민번호 900101.1234567")], 10.0)
    sent = json.dumps(fixed.kwargs["messages"], ensure_ascii=False)
    assert "5678" not in sent and "456789" not in sent and "1234567" not in sent


# ── 제공자 경계의 마지막 개인정보 확인(H2) ───────────────────────

@pytest.mark.parametrize("content", ["010⎯1234⎯5678", '{"question": "연락처 010\u200b1234\u200b5678"}', '{"history": [{"answer": "주민 900101 1234567"}]}'])
def test_provider_refuses_to_send_unmasked_numbers(content):
    server = Server(reply(OK))
    provider = server.provider()
    with pytest.raises(AIError) as caught:
        provider.complete_json(purpose="intent", model="m", messages=[{"role": "user", "content": content}], schema={}, max_tokens=5, deadline=server.now + 10)
    assert caught.value.kind == "blocked" and server.requests == []


def test_service_masks_every_string_before_serialising():
    fixed = Fixed({"intent": "other", "search_query": ""})
    AIService(fixed, intent_model="a", text_model="b").classify("010\n1234\n5678 문의", [HistoryTurn("계좌 110⎯123⎯456789", "주민 900101​1234567")], 10.0)
    sent = fixed.kwargs["messages"][1]["content"]
    assert "5678" not in sent and "456789" not in sent and "1234567" not in sent and sent.count("[번호 숨김]") == 3


# ── 요청 단위 취소(H3·H7) ─────────────────────────────────────

def scope_for(server, deadline=30.0):
    from app.cancel import CallScope
    return CallScope(server.now + deadline, clock=lambda: server.now)


def test_cancelled_scope_sends_nothing():
    server = Server(reply(OK))
    scope = scope_for(server)
    scope.cancel("cancelled")
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, scope=scope)
    assert caught.value.kind == "cancelled" and server.requests == []


def test_retry_is_not_sent_after_cancel():
    """502를 받는 동안 세션이 끝나면 재시도를 보내지 않는다."""
    server = Server()
    scope = scope_for(server)

    def fail_then_end(_):
        scope.cancel("cancelled")
        return reply("e", 502)

    server.actions = [fail_then_end, reply(OK)]
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, scope=scope)
    assert caught.value.kind == "cancelled" and len(server.requests) == 1


def test_precheck_runs_before_every_attempt():
    server = Server(reply("e", 503), reply(OK))
    seen = []
    assert call(server.provider(), server, precheck=lambda: seen.append(len(server.requests))) == OK
    assert seen == [0, 1]


def test_precheck_failure_stops_retry():
    class Gone(Exception):
        pass

    server = Server(reply("e", 503), reply(OK))
    state = {"n": 0}

    def precheck():
        state["n"] += 1
        if state["n"] == 2:
            raise Gone()

    with pytest.raises(Gone):
        call(server.provider(), server, precheck=precheck)
    assert len(server.requests) == 1


def test_scope_deadline_is_used_when_shorter():
    server = Server(reply(OK))
    scope = scope_for(server, deadline=5)
    call(server.provider(), server, scope=scope)
    assert server.requests[0].extensions["timeout"]["read"] <= 5


def test_late_success_after_cancel_is_discarded():
    server = Server()
    scope = scope_for(server)

    def late(_):
        scope.cancel("timeout")
        return reply(OK)

    server.actions = [late]
    with pytest.raises(AIError) as caught:
        call(server.provider(), server, scope=scope)
    assert caught.value.kind == "timeout" and server.provider().usage.prompt_tokens == 0


def test_pool_limits_stuck_threads():
    import threading as th
    release = th.Event()

    def stuck(request):
        release.wait(5)
        return reply(OK)

    provider = GroqProvider(SecretStr(KEY), base_url="https://ai.test/v1", transport=httpx.MockTransport(stuck), max_parallel=2)
    kinds = []
    for _ in range(4):
        try:
            provider.complete_json(purpose="intent", model="m", messages=[], schema={}, max_tokens=5, deadline=time.monotonic() + 0.15)
        except AIError as exc:
            kinds.append(exc.kind)
    assert provider.pool.running <= 2 and "unavailable" in kinds
    release.set()


def test_json_object_mode_puts_schema_in_system_prompt_and_still_validates():
    server = Server(reply(OK))
    provider = server.provider(response_format="json_object")
    out = provider.complete_json(purpose="intent", model="m", messages=[{"role": "system", "content": "분류기"}, {"role": "user", "content": "합성"}],
                                 schema={"type": "object", "required": ["ok"]}, max_tokens=50, deadline=server.now + 30)
    assert out == OK
    body = json.loads(server.requests[0].content)
    assert body["response_format"] == {"type": "json_object"} and "JSON 스키마" in body["messages"][0]["content"]
    bad = Server(reply({"wrong": 1}))
    with pytest.raises(AIError):  # 서버 검증은 그대로(형식이 다르면 다시 받고, 그래도 다르면 실패)
        bad.provider(response_format="json_object").complete_json(
            purpose="intent", model="m", messages=[{"role": "system", "content": "분류기"}], schema={}, max_tokens=50, deadline=bad.now + 30,
            validate=lambda d: "ok" in d)
