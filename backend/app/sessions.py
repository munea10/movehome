"""익명 서버 세션(COMP-02, FR-005·006, NFR-003, UC-006).

정책
- 회원가입 없이 무작위 토큰(HttpOnly 쿠키)으로 세션을 구분한다. 서버는 토큰 원문이 아니라 SHA-256 값으로만 보관한다.
- 생활 조건과 최근 대화(최대 5턴)를 이 프로세스 메모리에만 둔다. DB·파일·로그에 쓰지 않는다.
- 마지막 활동(세션 쿠키가 붙은 API 요청) 뒤 30분이 지나면 만료하고 데이터를 실제로 지운다.
  요청 때 즉시 확인하고, 주기 작업(sweep)도 만료된 세션을 지운다.
- 만료된 세션은 데이터 없이 "만료 표시"만 24시간 남겨 SESSION_EXPIRED 안내에 쓴다.
- 서버 재시작 시 모든 세션이 사라진다(의도된 동작). 다중 워커·다중 서버에서는 세션이 공유되지 않으므로
  단일 워커로 실행해야 하며, 확장 시 Redis 등 TTL 저장소로 바꿔야 한다.
- 사진 원본·인식 원문은 대화 맥락에 저장하지 않는다(ChatTurn은 마스킹한 텍스트만 받는다).
"""
import hashlib
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from .privacy import mask_sensitive

CHAT_CONTEXT_TURNS = 5
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)
_TOMBSTONE_TTL_S = 24 * 60 * 60
_MAX_TURN_TEXT = 2000


@dataclass(frozen=True)
class ChatTurn:
    """대화 맥락 1턴. 이미지·파일·인식 원문은 담지 않는다."""

    query: str
    answer: str | None
    intent: str | None = None


@dataclass
class SessionData:
    last_activity: float
    conditions: dict | None = None
    chat: deque[ChatTurn] = field(default_factory=lambda: deque(maxlen=CHAT_CONTEXT_TURNS))

    def add_turn(self, query: str, answer: str | None, intent: str | None = None) -> None:
        if not isinstance(query, str) or (answer is not None and not isinstance(answer, str)):
            raise TypeError("대화 맥락에는 텍스트만 저장합니다.")
        self.chat.append(ChatTurn(
            mask_sensitive(query)[:_MAX_TURN_TEXT],
            None if answer is None else mask_sensitive(answer)[:_MAX_TURN_TEXT],
            intent,
        ))

    def recent_turns(self) -> list[ChatTurn]:
        return list(self.chat)

    def clear_chat(self) -> None:
        self.chat.clear()

    def has_data(self) -> bool:
        return self.conditions is not None or len(self.chat) > 0


@dataclass(frozen=True)
class Lookup:
    status: Literal["active", "expired", "missing"]
    data: SessionData | None = None


def _key(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class SessionStore:
    def __init__(self, idle_seconds: float, *, max_sessions: int = 10_000, clock: Callable[[], float] = time.monotonic):
        self.idle_seconds = idle_seconds
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, SessionData] = OrderedDict()
        self._tombstones: OrderedDict[str, float] = OrderedDict()

    # ── 조회·생성 ────────────────────────────────────────
    def create(self) -> tuple[str, SessionData]:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        data = SessionData(last_activity=now)
        with self._lock:
            self._sweep_locked(now)
            while len(self._sessions) >= self.max_sessions:
                # 메모리 상한: 가장 오래 쓰지 않은 세션부터 지운다.
                old_key, _ = self._sessions.popitem(last=False)
                self._tombstone_locked(old_key, now)
            self._sessions[_key(token)] = data
        return token, data

    def lookup(self, token: str | None, *, touch: bool = True) -> Lookup:
        if not token or not _TOKEN.match(token):
            return Lookup("missing")
        key = _key(token)
        now = self._clock()
        with self._lock:
            data = self._sessions.get(key)
            if data is not None:
                if now - data.last_activity >= self.idle_seconds:
                    self._expire_locked(key, now)
                    return Lookup("expired")
                if touch:
                    data.last_activity = now
                    self._sessions.move_to_end(key)
                return Lookup("active", data)
            expired_at = self._tombstones.get(key)
            if expired_at is not None and now - expired_at < _TOMBSTONE_TTL_S:
                return Lookup("expired")
            return Lookup("missing")

    # ── 삭제 ─────────────────────────────────────────────
    def delete(self, token: str | None) -> None:
        """명시적 세션 종료. 데이터를 지우고 만료 표시는 남기지 않는다."""
        if not token or not _TOKEN.match(token):
            return
        key = _key(token)
        with self._lock:
            data = self._sessions.pop(key, None)
            if data is not None:
                data.conditions = None
                data.chat.clear()
            self._tombstones.pop(key, None)

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked(self._clock())

    def _sweep_locked(self, now: float) -> int:
        expired = [k for k, d in self._sessions.items() if now - d.last_activity >= self.idle_seconds]
        for key in expired:
            self._expire_locked(key, now)
        while self._tombstones:
            key, at = next(iter(self._tombstones.items()))
            if now - at < _TOMBSTONE_TTL_S and len(self._tombstones) <= self.max_sessions:
                break
            self._tombstones.popitem(last=False)
        return len(expired)

    def _expire_locked(self, key: str, now: float) -> None:
        data = self._sessions.pop(key, None)
        if data is not None:
            data.conditions = None
            data.chat.clear()
        self._tombstone_locked(key, now)

    def _tombstone_locked(self, key: str, now: float) -> None:
        self._tombstones[key] = now
        self._tombstones.move_to_end(key)

    # ── 상태(테스트·운영 확인용, 내용은 노출하지 않음) ─────────
    def count(self) -> int:
        with self._lock:
            return len(self._sessions)
