"""외부 AI로 실제로 바이트를 쓰기 직전의 전송 경계(H3·H5·H7).

DNS 조회·TCP 연결·TLS 준비는 끝났지만 요청을 아직 한 바이트도 쓰지 않은 순간에 gate()를 연다.
gate는 그 안에서 세션·대화·문서·남은 시간을 확인하고(예외면 쓰지 않음), 첫 쓰기 직전에 취소를 다시 확인한다.
- 확인(세션·문서)은 잠금 없이 하고, 확인을 마친 뒤 쓰기 직전에 CallScope.writing()이 취소·마감을 다시 확인하고 '쓰는 중'으로
  표시한다. 그래서 확인 중에 들어온 종료·초기화·시간 초과 뒤에는 쓰지 않는다(H7 5차: 종료가 확인 단계를 기다리지 않음).
  세션 종료·대화 초기화는 연결을 먼저 닫고(shutdown) 이미 시작한 첫 쓰기를 최대 1초만 기다린다. 요청 마감은 기다리지 않는다.
- 근거 문서는 같은 경계에서 DB 트랜잭션으로 행을 잠가(FOR SHARE) 확인하고 첫 쓰기 뒤에 놓는다. 철회·갱신은 그 뒤로 밀린다.
- 잠금은 응답을 기다리는 동안 잡지 않는다(첫 쓰기만). 쓰기는 로컬 소켓 버퍼로의 복사라 보통 짧다.
DNS가 멈춰 있는 동안 세션이 끝나면, DNS가 풀린 뒤 이 경계에서 막혀 요청은 처음부터 나가지 않는다.
이미 상대가 받은 요청을 되돌리지는 못한다.
"""
import socket
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import httpcore
import httpx

Gate = Callable[[], AbstractContextManager[Any]]


class _GuardedStream(httpcore.NetworkStream):
    def __init__(self, inner: httpcore.NetworkStream, gate: Gate, check, scopes):
        self._inner = inner
        self._gate = gate
        self._opened = False
        self._check, self._scopes = check, scopes
        self._undo = [scope.on_cancel(self._interrupt) for scope in scopes]

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, timeout)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if self._opened:
            self._check()
            self._inner.write(buffer, timeout)
            return
        with self._gate():
            self._inner.write(buffer, timeout)
            self._opened = True

    def close(self) -> None:
        self._interrupt()
        for undo in self._undo:
            undo()
        self._inner.close()

    def _interrupt(self) -> None:
        # 다른 스레드에서 멈춘 쓰기·읽기를 끊으려고 먼저 shutdown한다(H7 5차: close만으로는 막힌 send가 풀리지 않는 운영체제가 있다).
        try:
            sock = self._inner.get_extra_info("socket")
        except Exception:  # noqa: BLE001
            sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def start_tls(self, ssl_context, server_hostname: str | None = None, timeout: float | None = None) -> httpcore.NetworkStream:
        # TLS 준비(핸드셰이크)는 요청 내용이 아니다. 준비된 스트림의 첫 쓰기에서 경계를 연다.
        secured = self._inner.start_tls(ssl_context, server_hostname, timeout)
        for undo in self._undo:
            undo()
        return _GuardedStream(secured, self._gate, self._check, self._scopes)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _GuardedBackend(httpcore.NetworkBackend):
    def __init__(self, gate: Gate, check, scopes):
        self._inner = httpcore.SyncBackend()
        self._gate = gate
        self._check, self._scopes = check, scopes

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None) -> httpcore.NetworkStream:
        return _GuardedStream(self._inner.connect_tcp(host, port, timeout, local_address, socket_options), self._gate, self._check, self._scopes)

    def connect_unix_socket(self, path, timeout=None, socket_options=None) -> httpcore.NetworkStream:
        return _GuardedStream(self._inner.connect_unix_socket(path, timeout, socket_options), self._gate, self._check, self._scopes)

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class GuardedTransport(httpx.HTTPTransport):
    """실제 네트워크 전송. 연결마다 첫 쓰기 직전에 gate를 연다. 재시도·연결 재사용 없음(호출마다 새 연결)."""

    def __init__(self, gate: Gate, ssl_context, *, check=lambda: None, scopes=()):
        super().__init__(verify=ssl_context, retries=0)
        self._pool = httpcore.ConnectionPool(ssl_context=ssl_context, max_connections=1, retries=0, network_backend=_GuardedBackend(gate, check, scopes))


class GatedTransport(httpx.BaseTransport):
    """시험용 가짜 전송(MockTransport 등)에 같은 경계를 씌운다. 네트워크 단계가 없으므로 요청을 넘기기 직전에 연다."""

    def __init__(self, inner: httpx.BaseTransport, gate: Gate):
        self._inner = inner
        self._gate = gate

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with self._gate():
            request.read()
            return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()
