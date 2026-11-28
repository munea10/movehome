"""Chrome E2E 전용 앱(시험용, 운영에서 쓰지 않음). 외부 AI 대신 느린 가짜 제공자를 쓰고, 실제로 받은 호출을 파일에 적는다.

- 분류 호출을 E2E_AI_DELAY_S초 동안 멈춰, 첫 상담의 응답 전에 '새 대화'를 누르는 상황을 만든다.
- 전송 경계(transmit)를 연 뒤에만 '받은 것'으로 적는다. 세션 종료·대화 초기화로 취소되면 다음 호출(생성)은 시작되지 않는다.
DB·ChromaDB 없이 띄우므로 분류를 지나도 검색 단계에서 이용 불가(503)가 된다. 따라서 '생성 호출이 없다'만으로는
취소를 증명하지 못한다. 분류 대기 중 취소되면 'cancelled:…' 기록을 남기고, E2E는 그 기록으로 서버 측 취소를 확인한다.
"""
import json
import os
import time

from app.ai import AIError
from app.cancel import Cancelled
from app.config import get_settings
from app.main import create_app


class SlowProvider:
    def __init__(self, log_path: str, delay_s: float):
        self._log = log_path
        self._delay = delay_s

    def _write(self, purpose: str, event: str = "sent") -> None:
        with open(self._log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"purpose": purpose, "event": event, "at": time.time()}) + "\n")

    def complete_json(self, *, purpose, messages, validate=lambda _: True, scope=None, precheck=None, transmit=None, **_):
        try:
            if scope is not None:
                scope.check()
            if transmit is not None:
                with transmit():
                    self._write(purpose)
            else:
                self._write(purpose)
            end = time.monotonic() + self._delay
            while time.monotonic() < end:  # 응답을 기다리는 동안 취소되면 멈춘다
                if scope is not None:
                    scope.check()
                time.sleep(0.05)
        except Cancelled as exc:
            # 서버가 진행 중인 호출을 실제로 취소했다는 기록. 이 앱은 검색 단계가 없어(503) 생성 호출 유무만으로는
            # 취소 여부를 구분할 수 없으므로, E2E는 이 기록으로 서버 측 취소를 확인한다.
            self._write(purpose, f"cancelled:{exc.reason}")
            raise AIError("cancelled" if exc.reason == "cancelled" else "timeout") from None
        if purpose == "intent":
            return {"intent": "settlement", "search_query": ""}
        return {"answerable": False, "units": []}


def create():
    return create_app(get_settings(), ai_provider=SlowProvider(os.environ["E2E_AI_LOG"], float(os.environ.get("E2E_AI_DELAY_S", "3"))))
