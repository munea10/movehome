"""요청 단위 취소·마감(H3·H7)과 작업 스레드 한도.

CallScope: 한 상담 요청의 전체 마감 시각과 취소 상태. 세션 종료·만료·새 대화·전체 시간 초과 때 cancel()된다.
- 외부 호출·재시도·검색·답변 구성 전에 check()를 부른다. 취소됐으면 Cancelled를 던져 다음 단계를 시작하지 않는다.
- 진행 중인 호출은 on_cancel로 연결 닫기를 등록해 둔다. 취소하면 바로 닫는다(이미 상대가 받은 요청을 되돌리지는 못한다).

WorkPool: 동시에 돌 수 있는 작업 스레드 수의 한도. 자리는 작업이 실제로 끝날 때 반납한다.
요청이 시간 초과로 먼저 응답해도, 끝나지 않은 작업(DNS 대기 등 취소할 수 없는 동기 작업)은 계속 자리를 차지하므로
스레드가 요청마다 무한히 쌓이지 않는다. 자리가 없으면 기다리지 않고 Busy를 던진다.
"""
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from concurrent.futures import Future
from typing import Literal, TypeVar

Reason = Literal["timeout", "cancelled"]
T = TypeVar("T")


class Cancelled(Exception):
    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason = reason


class Busy(Exception):
    """작업 스레드 한도가 찼다."""


# 세션 종료·대화 초기화가 이미 시작한 첫 쓰기를 기다리는 최대 시간(H7 5차). 연결을 먼저 닫으므로 쓰기는 보통 바로 끝난다.
CANCEL_WAIT_S = 1.0


class CallScope:
    """H7 5차: 취소가 확인 단계·네트워크 종료를 기다리지 않는다.
    - _lock: 취소 상태·콜백·쓰기 중 표시만 잠깐 지킨다. 외부 작업·확인을 이 잠금 안에서 하지 않는다.
    - 전송 확인(세션·문서)은 어떤 잠금도 잡지 않고 한다(transmit은 들어올 때 확인만). 실제 첫 쓰기 직전에 writing()이
      잠금 안에서 취소·마감을 다시 확인하고 '쓰는 중'으로 표시한다. 확인 중 들어온 취소·마감 뒤에는 쓰지 않는다.
    - cancel(): 취소 의사를 기록하고 연결 닫기(콜백)를 먼저 부른다(멈춘 쓰기를 끊는다). wait=True(세션 종료·대화 초기화)는
      그 뒤 이미 시작한 첫 쓰기가 끝나기를 최대 CANCEL_WAIT_S만 기다린다. 확인 단계는 기다리지 않는다. wait=False(요청 마감)는 기다리지 않는다.
    한계: 이미 커널·상대에게 넘어간 바이트는 되돌리지 못한다.
    """

    def __init__(self, deadline: float, *, clock: Callable[[], float] = time.monotonic, conversation: str | None = None):
        self.deadline = deadline
        self.conversation = conversation
        self._clock = clock
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._writers: set[int] = set()  # 지금 첫 쓰기 중인 스레드
        self._reason: Reason | None = None
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._next = 0

    @property
    def reason(self) -> Reason | None:
        return self._reason

    @property
    def writing_now(self) -> bool:
        with self._lock:
            return bool(self._writers)

    def remaining(self) -> float:
        return self.deadline - self._clock()

    def cancel(self, reason: Reason, *, wait: bool = True) -> None:
        """취소 의사를 바로 기록하고 진행 중인 연결 닫기를 부른다(먼저 닫아 멈춘 쓰기를 끊는다).
        wait=True면 이미 시작한 첫 쓰기가 끝나기를 최대 CANCEL_WAIT_S 기다린다(쓰는 스레드 자신이 부르면 기다리지 않는다)."""
        self.finish_cancel(self.mark_cancelled(reason), wait=wait)

    def mark_cancelled(self, reason: Reason) -> list[Callable[[], None]]:
        """전송을 먼저 차단하고, 연결 종료는 호출자가 잠금 밖에서 한다."""
        with self._lock:
            if self._reason is not None:
                return []
            self._reason = reason
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
            return callbacks

    def finish_cancel(self, callbacks: list[Callable[[], None]], *, wait: bool) -> None:
        for callback in callbacks:
            try:
                callback()
            except Exception:  # noqa: BLE001, S110 - 연결 닫기 실패는 무시한다(결과는 어차피 버린다).
                pass
        if wait:
            until = time.monotonic() + CANCEL_WAIT_S
            me = threading.get_ident()
            with self._lock:
                while self._writers - {me}:
                    left = until - time.monotonic()
                    if left <= 0:
                        break
                    self._idle.wait(left)

    def check(self) -> None:
        """취소됐거나 마감이 지났으면 Cancelled. 지났으면 이 시점에 취소 상태로 바꾼다(기다리지 않음)."""
        if self._reason is None and self._clock() >= self.deadline:
            self.cancel("timeout", wait=False)
        if self._reason is not None:
            raise Cancelled(self._reason)

    def ready(self) -> None:
        """확인(잠금 없이 기다리지 않음). 취소됐거나 마감이 지났으면 Cancelled."""
        self.check()

    @contextmanager
    def transmit(self) -> Iterator[None]:
        """전송 경계의 바깥(세션·문서 확인 구간). 들어올 때 취소·마감만 확인하고 잠금은 잡지 않는다.
        실제 첫 쓰기는 안에서 writing()으로 감싼다."""
        self.ready()
        yield

    @contextmanager
    def writing(self) -> Iterator[None]:
        """실제 첫 쓰기 구간. 들어올 때 잠금 안에서 취소·마감을 다시 확인하고(거부면 쓰지 않음) '쓰는 중'으로 표시한다."""
        me = threading.get_ident()
        with self._lock:
            reason = self._reason
            if reason is None and self._clock() < self.deadline:
                self._writers.add(me)
            else:
                reason = reason or "timeout"
        if reason is not None:
            self.cancel(reason, wait=False)
            raise Cancelled(reason)
        try:
            yield
        finally:
            with self._lock:
                self._writers.discard(me)
                self._idle.notify_all()

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """취소될 때 부를 함수를 등록한다. 이미 취소됐으면 바로 부른다. 돌려받은 함수로 등록을 푼다."""
        with self._lock:
            if self._reason is None:
                key = self._next
                self._next += 1
                self._callbacks[key] = callback
                return lambda: self._callbacks.pop(key, None)
        callback()
        return lambda: None


class WorkPool:
    def __init__(self, size: int, name: str):
        self.size = size
        self._name = name
        self._slots = threading.BoundedSemaphore(size)
        self._lock = threading.Lock()
        self._running = 0

    @property
    def running(self) -> int:
        with self._lock:
            return self._running

    def submit(self, fn: Callable[[], T]) -> "Future[T]":
        if not self._slots.acquire(blocking=False):
            raise Busy(self._name)
        future: Future[T] = Future()
        with self._lock:
            self._running += 1

        def work() -> None:
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(fn())
                    except BaseException as exc:  # noqa: BLE001 - 결과로 넘긴다.
                        future.set_exception(exc)
            finally:
                with self._lock:
                    self._running -= 1
                self._slots.release()

        threading.Thread(target=work, name=self._name, daemon=True).start()
        return future
