"""전송 경계(scope.transmit)와 세션 저장소 취소의 잠금 순서.

전송 경계는 scope 잠금을 잡은 채 세션·대화 확인(guard → 저장소 잠금)을 한다.
세션 종료·대화 초기화·만료 정리가 저장소 잠금을 잡은 채 scope.cancel()(scope 잠금)을 부르면 두 잠금을 반대 순서로 잡아
서로를 영원히 기다린다(전역 세션 잠금이 막혀 모든 요청이 멈춘다). 이전 대화를 쓰는 요청의 첫 쓰기와 초기화·종료가 겹칠 때 생긴다.
"""
import threading
import time

import pytest

from app.cancel import CallScope, Cancelled
from app.sessions import SessionStore

STUCK_S = 3.0  # 교착이면 끝나지 않는다. 정상이면 수십 ms.


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _overlap(store: SessionStore, token: str, conversation: str, invalidate) -> tuple[bool, list]:
    """전송 경계 안에서 저장소를 확인하는 동안 다른 스레드가 무효화한다. (끝났는지, 경계 안의 확인 결과) """
    scope = CallScope(time.monotonic() + 30)
    ticket = store.begin_chat([token], conversation, [], scope=scope)
    inside, invalidating = threading.Event(), threading.Event()
    seen: list = []

    def sender():
        try:
            with scope.transmit():
                inside.set()
                invalidating.wait(1)
                time.sleep(0.1)  # 무효화 스레드가 저장소 잠금을 잡고 cancel()에 들어갈 시간
                seen.append(store.chat_alive([token], ticket))  # guard와 같은 확인
        except Cancelled as exc:
            seen.append(exc.reason)

    def other():
        inside.wait(1)
        invalidating.set()
        invalidate()

    threads = [threading.Thread(target=sender, daemon=True), threading.Thread(target=other, daemon=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(STUCK_S)
    return not any(t.is_alive() for t in threads), seen + [scope.reason]


@pytest.mark.parametrize("how", ["reset", "delete", "sweep"])
def test_transmit_check_and_invalidation_do_not_deadlock(how):
    clock = Clock()
    store = SessionStore(30 * 60, clock=clock)
    token, _ = store.create()
    conversation = "c" * 22

    def invalidate():
        if how == "reset":
            store.reset_conversation([token], conversation)
        elif how == "delete":
            store.delete(token)
        else:
            clock.now += 31 * 60
            store.sweep()

    finished, seen = _overlap(store, token, conversation, invalidate)
    assert finished, "전송 경계와 세션 무효화가 서로를 기다린다(교착)"
    # 순서는 둘 중 하나: 확인이 먼저면 살아 있음을 보고 쓰기를 마친 뒤 취소되고, 무효화가 먼저면 확인이 죽었음을 본다.
    assert seen[-1] == "cancelled"
    # 무효화가 끝난 뒤에는 저장소가 정상 동작한다(전역 잠금이 풀려 있다).
    assert store.count() in (0, 1)
