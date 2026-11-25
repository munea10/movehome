"""익명 서버 세션(COMP-02, FR-005·006, NFR-003, UC-006).

정책
- 회원가입 없이 무작위 토큰(HttpOnly 쿠키)으로 세션을 구분한다. 서버는 토큰 원문이 아니라 SHA-256 값으로만 보관한다.
- 생활 조건과 최근 대화(최대 5턴)를 이 프로세스 메모리에만 둔다. DB·파일·로그에 쓰지 않는다.
- 마지막 활동(세션 쿠키가 붙은 API 요청) 뒤 30분이 지나면 만료하고 데이터를 실제로 지운다.
  요청 때 즉시 확인하고, 주기 작업(sweep)도 만료된 세션을 지운다.
- 만료된 세션은 데이터 없이 "만료 표시"만 24시간 남겨 SESSION_EXPIRED 안내에 쓴다.
- 새 세션은 start()로만 만든다. 저장은 지금 살아 있는 세션에만 하고, 종료·만료·정리·알 수 없는 토큰에는 쓰지 않는다.
  따라서 종료 표시가 정리되거나 서버가 재시작돼도 이전 요청이 지운 조건을 되살리지 못한다(표시는 안내에만 쓴다).
- 토큰마다 쿠키 이름이 다르므로(public_id) 이전 세션의 늦은 응답이 새 세션의 쿠키를 지우거나 덮어쓰지 못한다.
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
from collections.abc import Callable, Iterable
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
    # 동시에 시작한 세션이 여럿이면 가장 나중에 저장한 것, 저장한 것이 없으면 먼저 만든 것을 쓴다.
    # 늦게 도착한 시작 요청이 만든 빈 세션이 이미 저장한 세션을 가리지 않게 한다.
    created: int = 0
    saved: int = 0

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


# 끝난 이유: 미사용 만료, 메모리 상한으로 정리, 명시적 종료
ClosedReason = Literal["idle", "evicted", "ended"]


@dataclass(frozen=True)
class Lookup:
    """active: 사용 중, expired: 미사용 만료·상한 정리, missing: 명시적으로 종료했거나 알 수 없는 토큰."""

    status: Literal["active", "expired", "missing"]
    data: SessionData | None = None
    reason: ClosedReason | None = None


@dataclass(frozen=True)
class Resolved:
    """요청에 실린 토큰들의 판정. data는 지금 쓸 세션(없으면 None), dead는 더 쓸 수 없는 토큰."""

    data: SessionData | None
    expired: bool
    dead: tuple[str, ...]
    new_token: str | None = None


def is_token(value: str) -> bool:
    return _TOKEN.match(value) is not None


def public_id(token: str) -> str:
    """쿠키 이름에 붙이는 공개 식별자. 토큰에서 정해지므로 이름과 값이 어긋난 쿠키를 걸러낼 수 있고, 토큰은 알아낼 수 없다."""
    return hashlib.sha256(b"movehome-session-name:" + token.encode("ascii")).hexdigest()[:16]


def _key(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class SessionStore:
    def __init__(self, idle_seconds: float, *, max_sessions: int = 10_000, clock: Callable[[], float] = time.monotonic):
        self.idle_seconds = idle_seconds
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, SessionData] = OrderedDict()
        self._tombstones: OrderedDict[str, tuple[float, ClosedReason]] = OrderedDict()
        self._sequence = 0

    # ── 조회·생성 ────────────────────────────────────────
    def create(self) -> tuple[str, SessionData]:
        with self._lock:
            return self._create_locked(self._clock())

    def lookup(self, token: str | None, *, touch: bool = True) -> Lookup:
        with self._lock:
            return self._find_locked(token, self._clock(), touch)

    def resolve(self, tokens: Iterable[str], *, touch: bool = True) -> Resolved:
        with self._lock:
            return self._resolve_locked(tokens, self._clock(), touch)

    def start(self, tokens: Iterable[str]) -> Resolved:
        """살아 있는 세션이 있으면 그대로 쓰고, 없으면 새 세션을 만든다(새 사용자 활동)."""
        with self._lock:
            now = self._clock()
            found = self._resolve_locked(tokens, now, True)
            if found.data is not None:
                return found
            token, data = self._create_locked(now)
            return Resolved(data, found.expired, found.dead, token)

    # ── 생활 조건 ────────────────────────────────────────
    def save_conditions(self, tokens: Iterable[str], conditions: dict) -> Resolved:
        """세션 확인과 쓰기를 한 잠금 안에서 처리한다. 살아 있는 세션이 없으면 아무것도 쓰지 않는다(data=None)."""
        with self._lock:
            found = self._resolve_locked(tokens, self._clock(), True)
            if found.data is not None:
                found.data.conditions = conditions
                found.data.saved = self._next_locked()
            return found

    def clear_conditions(self, tokens: Iterable[str]) -> Resolved:
        with self._lock:
            now = self._clock()
            tokens = list(tokens)
            found = self._resolve_locked(tokens, now, True)
            for token in tokens:
                data = self._find_locked(token, now, False).data
                if data is not None:
                    data.conditions = None
            return found

    # ── 삭제 ─────────────────────────────────────────────
    def delete(self, token: str | None) -> None:
        """명시적 세션 종료. 데이터를 지우고, 만료가 아니라 종료로 기록한다."""
        if not token or not is_token(token):
            return
        key = _key(token)
        with self._lock:
            if key in self._sessions or key in self._tombstones:
                self._close_locked(key, self._clock(), "ended")

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked(self._clock())

    # ── 잠금 안에서만 부르는 내부 함수 ─────────────────────
    def _next_locked(self) -> int:
        self._sequence += 1
        return self._sequence

    def _create_locked(self, now: float) -> tuple[str, SessionData]:
        token = secrets.token_urlsafe(32)
        data = SessionData(last_activity=now, created=self._next_locked())
        self._sweep_locked(now)
        while len(self._sessions) >= self.max_sessions:
            # 메모리 상한: 가장 오래 쓰지 않은 세션부터 지운다.
            self._close_locked(next(iter(self._sessions)), now, "evicted")
        self._sessions[_key(token)] = data
        return token, data

    def _find_locked(self, token: str | None, now: float, touch: bool) -> Lookup:
        if not token or not is_token(token):
            return Lookup("missing")
        key = _key(token)
        data = self._sessions.get(key)
        if data is not None:
            if now - data.last_activity >= self.idle_seconds:
                self._close_locked(key, now, "idle")
                return Lookup("expired", reason="idle")
            if touch:
                data.last_activity = now
                self._sessions.move_to_end(key)
            return Lookup("active", data)
        at, reason = self._tombstones.get(key, (None, None))
        if at is None or now - at >= _TOMBSTONE_TTL_S:
            return Lookup("missing")
        return Lookup("missing" if reason == "ended" else "expired", reason=reason)

    def _resolve_locked(self, tokens: Iterable[str], now: float, touch: bool) -> Resolved:
        best: tuple[str, SessionData] | None = None
        expired = False
        dead: list[str] = []
        for token in tokens:
            found = self._find_locked(token, now, False)
            if found.data is None:
                dead.append(token)
                expired = expired or found.status == "expired"
            elif best is None or (found.data.saved, -found.data.created) > (best[1].saved, -best[1].created):
                best = (token, found.data)
        if best is not None and touch:
            self._find_locked(best[0], now, True)
        return Resolved(best[1] if best else None, expired, tuple(dead))

    def _sweep_locked(self, now: float) -> int:
        expired = [k for k, d in self._sessions.items() if now - d.last_activity >= self.idle_seconds]
        for key in expired:
            self._close_locked(key, now, "idle")
        while self._tombstones:
            key, (at, _) = next(iter(self._tombstones.items()))
            if now - at < _TOMBSTONE_TTL_S:
                break
            self._tombstones.popitem(last=False)
        return len(expired)

    def _close_locked(self, key: str, now: float, reason: ClosedReason) -> None:
        data = self._sessions.pop(key, None)
        if data is not None:
            data.conditions = None
            data.chat.clear()
        self._tombstones[key] = (now, reason)
        self._tombstones.move_to_end(key)
        while len(self._tombstones) > self.max_sessions:
            self._tombstones.popitem(last=False)

    # ── 상태(테스트·운영 확인용, 내용은 노출하지 않음) ─────────
    def count(self) -> int:
        with self._lock:
            return len(self._sessions)
