"""익명 서버 세션(COMP-02, FR-005·006, NFR-003, UC-006).

정책
- 회원가입 없이 무작위 토큰(HttpOnly 쿠키)으로 세션을 구분한다. 서버는 토큰 원문이 아니라 SHA-256 값으로만 보관한다.
- 생활 조건과 대화 해시를 이 프로세스 메모리에만 둔다. DB·파일·로그에 쓰지 않는다. 대화 원문은 서버에 두지 않는다.
- 마지막 활동(세션 쿠키가 붙은 API 요청) 뒤 30분이 지나면 그 순간부터 조회·저장·상담에 쓸 수 없고(논리 삭제),
  정리 작업이 가장 먼저 만료될 시각에 맞춰 깨어나 메모리에서 지운다(물리 삭제, 지연은 정리 작업의 깨어나는 오차 수준).
- 만료된 세션은 데이터 없이 "만료 표시"만 24시간 남겨 SESSION_EXPIRED 안내에 쓴다.
- 새 세션은 start()로만 만든다. 저장은 지금 살아 있는 세션에만 하고, 종료·만료·정리·알 수 없는 토큰에는 쓰지 않는다.
- 토큰마다 쿠키 이름이 다르므로(public_id) 이전 세션의 늦은 응답이 새 세션의 쿠키를 지우거나 덮어쓰지 못한다.
- 서버 재시작 시 모든 세션이 사라진다(의도된 동작). 다중 워커·다중 서버에서는 세션이 공유되지 않으므로
  단일 워커로 실행해야 하며, 확장 시 Redis 등 TTL 저장소로 바꿔야 한다.
- 사진 원본·인식 원문은 대화 맥락에 저장하지 않는다(ChatTurn은 마스킹한 텍스트만 받는다).

세션 식별(H3·C1~C7): 응답 머리글 X-MoveHome-Session에 지금 쓴 세션의 공개 식별자(public_id, 토큰이 아님)를 준다.
요청이 같은 머리글로 기대하는 세션을 밝히면 그 세션이 지금 살아 있을 때만 쓰고, 아니면 아무것도 쓰지 않고
X-MoveHome-Session-Closed로 끝난 세션의 식별자를 준다. 시각을 비교하지 않고 "어느 세션의 응답인지"를 정확히 알 수 있다.
상담 요청은 CallScope로 세션·대화에 등록되고, 세션 종료·만료·정리·대화 초기화 때 즉시 취소된다
(아직 시작하지 않은 외부 호출과 재시도는 보내지 않는다).
"""
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

from .cancel import CallScope
from .errors import ApiError
from .privacy import mask_sensitive

CHAT_CONTEXT_TURNS = 5
MAX_CONVERSATIONS = 4  # 같은 브라우저의 탭마다 대화가 따로 있을 수 있다.
MAX_RETIRED_CONVERSATIONS = 32
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)
_PUBLIC_ID = re.compile(r"^[0-9a-f]{16}$")
_START = re.compile(r"^[0-9a-f]{32}$")  # 세션 시작 1회의 일회용 무작위 값(C2 4차)
_START_TTL_S = 10 * 60  # 시작 기록·무효화 기록을 두는 시간(요청 제한 시간보다 충분히 길게)
MAX_STARTS_PER_REVOKE = 16
_TOMBSTONE_TTL_S = 24 * 60 * 60
# 초기화 세대(C2 5차): 세션 종료로 무효화한 브라우저 세대 값의 공개 해시를 이 시간만 둔다(세대 쿠키는 브라우저를 닫으면 사라진다).
_GEN_TTL_S = 24 * 60 * 60
_GEN = re.compile(r"^[0-9a-f]{32}$")
_MAX_TURN_TEXT = 2000
MAX_ANSWER_DIGEST = 1000  # 프론트가 이전 답변을 이 길이까지만 보낸다.


@dataclass(frozen=True)
class ChatTurn:
    """대화 맥락 1턴. 이미지·파일·인식 원문은 담지 않는다."""

    query: str
    answer: str | None
    intent: str | None = None


@dataclass(eq=False)
class SessionData:
    last_activity: float
    generation: str | None = None
    conditions: dict | None = None
    chat: deque[ChatTurn] = field(default_factory=lambda: deque(maxlen=CHAT_CONTEXT_TURNS))
    # 동시에 시작한 세션이 여럿이면 가장 나중에 저장한 것, 저장한 것이 없으면 먼저 만든 것을 쓴다.
    created: int = 0
    saved: int = 0
    public_id: str = ""
    # 상담 대화(FR-005). 원문은 두지 않고 세션별 비밀키로 만든 해시만 대화마다 최근 5턴 둔다.
    chat_key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    conversations: OrderedDict[str, deque[tuple[str, str | None]]] = field(default_factory=OrderedDict)
    # 이 세션을 쓰는 진행 중 상담 요청
    scopes: set[CallScope] = field(default_factory=set)
    # 끝난 대화의 요청이 돌아오지 않도록 상한에 도달하면 이 세션에서 추가 대화를 열지 않는다.
    reset_ids: set[str] = field(default_factory=set)

    def digest(self, text: str) -> str:
        return hmac.new(self.chat_key, text.encode("utf-8"), hashlib.sha256).hexdigest()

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
        self.conversations.clear()

    def has_data(self) -> bool:
        return self.conditions is not None or len(self.chat) > 0 or any(self.conversations.values())


@dataclass(frozen=True)
class ChatTicket:
    """이번 상담 요청이 기댈 수 있는 세션·대화. data가 None이면 세션이 없어 이전 대화를 쓰지 않는다.
    closed: 요청이 기대한 세션이 이미 끝났음(아무것도 하지 않고 401)."""

    data: SessionData | None
    conversation: str | None
    history: tuple[tuple[str, str | None], ...]  # 확인된 이전 대화(마스킹한 값)
    closed: tuple[str, ...] = ()
    reset: bool = False  # 이미 '새 대화'로 초기화한 식별자의 요청(늦게 도착한 첫 요청 포함)


# 끝난 이유: 미사용 만료, 메모리 상한으로 정리, 명시적 종료
ClosedReason = Literal["idle", "evicted", "ended", "merged"]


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
    # 끝난 세션의 공개 식별자(쿠키에 실려 온 끝난 세션 + 요청이 기대했지만 끝난 세션)
    closed: tuple[str, ...] = ()
    # 합쳐진 빈 세션 → 남은 세션(C2). 그 세션에 묶인 탭은 데이터를 지우지 않고 남은 세션으로 옮긴다.
    moved: tuple[tuple[str, str], ...] = ()
    # 이 시작은 종료 전에 시작했고 종료 때 무효화됐다(C2 4차): 세션을 만들지도, 기존 세션을 돌려주지도 않는다.
    revoked: bool = False
    # 시작 요청이 기대한(이 탭이 묶인) 세션이 이미 끝났다(C2 5차): 새 세션으로 대신하지 않는다(이전 탭 데이터가 새 세션으로 옮겨 가지 않게).
    refused: bool = False

    @property
    def session_id(self) -> str | None:
        return self.data.public_id if self.data else None


class SessionStoreFull(Exception):
    """세션 저장소가 데이터가 있는 세션으로 가득 찼다(새 세션 거부, 기존 데이터 보존)."""


def is_token(value: str) -> bool:
    return _TOKEN.match(value) is not None


def is_public_id(value: str | None) -> bool:
    return value is not None and _PUBLIC_ID.match(value) is not None


def is_start(value: str | None) -> bool:
    return value is not None and _START.match(value) is not None


def is_generation(value: str | None) -> bool:
    return value is not None and _GEN.match(value) is not None


def generation_public(value: str) -> str:
    """세대 쿠키 값 → 탭에 알려 주는 공개 값(쿠키 값은 알아낼 수 없다)."""
    return hashlib.sha256(b"movehome-session-generation:" + value.encode("ascii")).hexdigest()[:32]


def _start_key(start: str) -> str:
    return hashlib.sha256(b"movehome-session-start:" + start.encode("ascii")).hexdigest()


def public_id(token: str) -> str:
    """쿠키 이름에 붙이는 공개 식별자. 토큰에서 정해지므로 이름과 값이 어긋난 쿠키를 걸러낼 수 있고, 토큰은 알아낼 수 없다."""
    return hashlib.sha256(b"movehome-session-name:" + token.encode("ascii")).hexdigest()[:16]


def _key(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class _StoreLock:
    """세션 변경과 함께 새 쓰기를 차단하고, 잠금 밖에서 연결을 끊는다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: list[tuple[CallScope, list[Callable[[], None]]]] = []

    def defer_cancel(self, scope: CallScope) -> None:
        self._pending.append((scope, scope.mark_cancelled("cancelled")))

    def __enter__(self) -> "_StoreLock":
        self._lock.acquire()
        return self

    def __exit__(self, *exc) -> None:
        pending, self._pending = self._pending, []
        self._lock.release()
        # 종료를 기다리는 동안 다른 요청도 취소 신호와 연결 종료를 바로 받는다.
        for scope, callbacks in pending:
            scope.finish_cancel(callbacks, wait=False)


class SessionStore:
    def __init__(self, idle_seconds: float, *, max_sessions: int = 10_000, clock: Callable[[], float] = time.monotonic):
        self.idle_seconds = idle_seconds
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = _StoreLock()
        self._sessions: OrderedDict[str, SessionData] = OrderedDict()
        self._tombstones: OrderedDict[str, tuple[float, ClosedReason]] = OrderedDict()
        self._sequence = 0
        self.changed = threading.Event()
        # 합친 세션의 공개 식별자 → 남은 세션의 공개 식별자(최근 것만)
        self._moved: OrderedDict[str, str] = OrderedDict()  # 세션이 생기면 정리 작업이 다음 만료 시각을 다시 계산한다.
        # 세션 시작(C2 4차): 시작 값의 해시 → (기록 시각, 그 시작이 만든 세션 키). 무효화한 시작 값의 해시 → 무효화 시각.
        # 시작 값은 시작 1회마다 새로 만든 무작위 값이라 사용자·브라우저를 이어 주지 않고, 10분 뒤 지운다(영구 식별자 아님).
        self._starts: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._revoked_starts: OrderedDict[str, float] = OrderedDict()
        # 초기화 세대(C2 5차): 세션 종료(초기화)로 무효화한 세대의 공개 값 → 무효화 시각. 이 프로세스 메모리에만, 24시간·상한까지.
        self._revoked_gens: OrderedDict[str, float] = OrderedDict()
        self._active_gens: OrderedDict[str, float] = OrderedDict()
        # 초기화로 새로 준 세대(그 세대가 없을 때 열린 탭은 초기화 전 탭으로 본다)
        self._reset_born: OrderedDict[str, float] = OrderedDict()

    # ── 조회·생성 ────────────────────────────────────────
    def create(self) -> tuple[str, SessionData]:
        with self._lock:
            return self._create_locked(self._clock())

    def lookup(self, token: str | None, *, touch: bool = True) -> Lookup:
        with self._lock:
            return self._find_locked(token, self._clock(), touch)

    def resolve(self, tokens: Iterable[str], *, touch: bool = True, expected: str | None = None) -> Resolved:
        with self._lock:
            return self._resolve_locked(tokens, self._clock(), touch, expected)

    def start(self, tokens: Iterable[str], start: str | None = None, expected: str | None = None, *, generation: str | None = None) -> Resolved:
        """살아 있는 세션이 있으면 그대로 쓰고, 없으면 새 세션을 만든다(새 사용자 활동).

        start: 이 시작 요청의 일회용 값(C2 4차). 종료 때 이미 무효화된 값이면(종료 전에 시작해 늦게 도착한 요청) 아무 세션도
        만들거나 돌려주지 않는다(revoked). 새 세션을 만들면 그 세션을 이 값에 기록해, 나중에 무효화되면 닫을 수 있게 한다."""
        with self._lock:
            now = self._clock()
            self._require_generation_locked(generation)
            self._prune_starts_locked(now)
            key = _start_key(start) if is_start(start) else None
            if key is not None and key in self._revoked_starts:
                return Resolved(None, False, (), revoked=True)
            if expected is not None:
                # 이 탭은 이미 어떤 세션에 묶여 있다. 그 세션이 끝났으면(초기화·만료) 새 세션을 만들어 이전 데이터를 옮기지 않는다(C2 5차).
                # 탭은 401로 끝난 세션을 알게 되어 데이터를 지운 뒤, 묶이지 않은 새 시작으로 다시 시작한다.
                found = self._resolve_locked(tokens, now, True, expected)
                if found.data is None:
                    return Resolved(None, True, found.dead, closed=found.closed, moved=found.moved, refused=True)
                return found
            found = self._resolve_locked(tokens, now, True)
            if found.data is not None:
                return found
            token, data = self._create_locked(now)
            data.generation = generation
            if key is not None:
                self._starts[key] = (now, _key(token))
                while len(self._starts) > self.max_sessions:
                    self._starts.popitem(last=False)
            return Resolved(data, found.expired, found.dead, token, found.closed)

    def revoke_starts(self, starts: Iterable[str]) -> list[str]:
        """종료 전에 시작했지만 종료 때 아직 끝나지 않은 세션 시작들을 무효화한다(C2 4차).
        이미 세션을 만들었으면 그 세션을 종료로 닫고(데이터 삭제), 아직 도착하지 않았으면 도착해도 세션을 만들지 않게 기록한다.
        다른 세션(이 값으로 만들지 않은 세션)은 건드리지 않는다. 닫은 세션의 공개 식별자를 돌려준다."""
        closed: list[str] = []
        with self._lock:
            now = self._clock()
            self._prune_starts_locked(now)
            for start in list(dict.fromkeys(starts))[:MAX_STARTS_PER_REVOKE]:
                if not is_start(start):
                    continue
                key = _start_key(start)
                self._revoked_starts[key] = now
                self._revoked_starts.move_to_end(key)
                created = self._starts.pop(key, None)
                if created is not None:
                    data = self._sessions.get(created[1])
                    if data is not None:
                        closed.append(data.public_id)
                        self._close_locked(created[1], now, "ended")
            while len(self._revoked_starts) > self.max_sessions:
                self._revoked_starts.popitem(last=False)
        return closed

    # ── 초기화 세대(C2 5차) ─────────────────────────────────────
    def generation_revoked(self, *values: str | None) -> bool:
        with self._lock:
            self._prune_gens_locked(self._clock())
            return any(v is not None and v in self._revoked_gens for v in values)

    def issue_generation(self, value: str, *, reset: bool = False) -> None:
        with self._lock:
            now = self._clock()
            self._prune_gens_locked(now)
            self._active_gens[value] = now
            if reset:
                self._reset_born[value] = now
            while len(self._active_gens) > self.max_sessions:
                expired, _ = self._active_gens.popitem(last=False)
                self._reset_born.pop(expired, None)

    def generation_active(self, value: str) -> bool:
        with self._lock:
            self._prune_gens_locked(self._clock())
            return value in self._active_gens

    def touch_generation(self, value: str | None) -> None:
        if value is None:
            return
        with self._lock:
            now = self._clock()
            self._prune_gens_locked(now)
            if value in self._active_gens:
                self._active_gens[value] = now
                self._active_gens.move_to_end(value)

    def _require_generation_locked(self, value: str | None) -> None:
        if value is not None:
            self._prune_gens_locked(self._clock())
            if value not in self._active_gens:
                raise ApiError(401, "SESSION_EXPIRED", headers={"X-MoveHome-Generation-Reset": "1"})
            self._active_gens[value] = self._clock()
            self._active_gens.move_to_end(value)

    def revoke_generations(self, values: Iterable[str | None]) -> list[str]:
        with self._lock:
            now = self._clock()
            self._prune_gens_locked(now)
            revoked = {value for value in values if value is not None and is_generation(value)}
            for value in revoked:
                self._active_gens.pop(value, None)
                self._reset_born.pop(value, None)
                self._revoked_gens[value] = now
                self._revoked_gens.move_to_end(value)
            while len(self._revoked_gens) > self.max_sessions:
                self._revoked_gens.popitem(last=False)

            closed = []
            if revoked:
                for key, data in list(self._sessions.items()):
                    if data.generation in revoked:
                        closed.append(data.public_id)
                        self._close_locked(key, now, "ended")
            return closed

    def generation_reset_born(self, value: str | None) -> bool:
        with self._lock:
            self._prune_gens_locked(self._clock())
            return value is not None and value in self._reset_born

    def _prune_gens_locked(self, now: float) -> None:
        for table, ttl in ((self._active_gens, self.idle_seconds), (self._revoked_gens, _GEN_TTL_S)):
            while table:
                if now - next(iter(table.values())) < ttl:
                    break
                key, _ = table.popitem(last=False)
                if table is self._active_gens:
                    self._reset_born.pop(key, None)

    def _prune_starts_locked(self, now: float) -> None:
        for table in (self._starts, self._revoked_starts):
            while table:
                at = next(iter(table.values()))
                if now - (at[0] if isinstance(at, tuple) else at) < _START_TTL_S:
                    break
                table.popitem(last=False)

    # ── 생활 조건 ────────────────────────────────────────
    def save_conditions(self, tokens: Iterable[str], conditions: dict, expected: str | None = None, *, generation: str | None = None) -> Resolved:
        """세션 확인과 쓰기를 한 잠금 안에서 처리한다. 살아 있는 세션이 없거나 기대한 세션이 아니면 아무것도 쓰지 않는다(data=None)."""
        with self._lock:
            self._require_generation_locked(generation)
            found = self._resolve_locked(tokens, self._clock(), True, expected)
            if found.data is not None:
                found.data.conditions = conditions
                found.data.saved = self._next_locked()
            return found

    def clear_conditions(self, tokens: Iterable[str], expected: str | None = None) -> Resolved:
        """기대한 세션이 있으면 그 세션의 조건만, 없으면(이전 방식) 실려 온 살아 있는 모든 세션의 조건을 지운다."""
        with self._lock:
            now = self._clock()
            tokens = list(tokens)
            found = self._resolve_locked(tokens, now, True, expected)
            if expected is not None:
                if found.data is not None:
                    found.data.conditions = None
                return found
            for token in tokens:
                data = self._find_locked(token, now, False).data
                if data is not None:
                    data.conditions = None
            return found

    # ── 상담 대화(FR-005) ───────────────────────────────────
    def begin_chat(
        self, tokens: Iterable[str], conversation: str | None, history: list[tuple[str, str | None]], *,
        expected: str | None = None, scope: CallScope | None = None, generation: str | None = None,
    ) -> ChatTicket:
        """요청에 실린 이전 대화가 지금 살아 있는 세션의 같은 대화에서 서버가 실제로 답한 내용인지 확인한다.

        - 기대한 세션(expected)이 끝났으면 closed를 채워 돌려준다(아무것도 쓰지 않음).
        - 세션이 없으면 분석을 등록하지 않는다.
        - 대화 식별자가 없거나 이 세션에 없는 것(초기화·만료·다른 세션)이면 새 대화를 시작하고 이전 대화를 버린다.
        - 서버가 답한 적 없는 내용이면 이전 대화를 버린다. 질문은 맞고 답변만 다르면 답변만 버린다.
        scope를 주면 이 세션·대화에 등록해, 세션이 끝나거나 대화를 초기화하면 바로 취소되게 한다(검사와 등록이 한 잠금 안).
        """
        with self._lock:
            self._require_generation_locked(generation)
            found = self._resolve_locked(tokens, self._clock(), True, expected)
            data = found.data
            if data is None:
                return ChatTicket(None, None, (), found.closed if expected else ())
            if conversation and conversation in data.reset_ids:
                return ChatTicket(data, conversation, (), reset=True)
            stored = data.conversations.get(conversation) if conversation else None
            if stored is None:
                if len(data.reset_ids) >= MAX_RETIRED_CONVERSATIONS:
                    return ChatTicket(data, conversation, (), reset=True)
                # 프론트가 정한 새 대화 식별자를 쓴다(첫 응답 전에도 '새 대화'로 서버에서 취소할 수 있게). 없으면 서버가 만든다.
                # 이 세션 안에서만 쓰이고 이전 대화 해시가 없으므로 이전 대화를 받아들이지 않는다.
                conversation = conversation or secrets.token_urlsafe(16)
                data.conversations[conversation] = deque(maxlen=CHAT_CONTEXT_TURNS)
                while len(data.conversations) > MAX_CONVERSATIONS:
                    self._drop_conversation_locked(data, next(iter(data.conversations)))
                accepted: tuple[tuple[str, str | None], ...] = ()
            else:
                data.conversations.move_to_end(conversation)
                accepted = self._verify_history(data, list(stored), history)
            if scope is not None:
                scope.conversation = conversation
                data.scopes.add(scope)
            return ChatTicket(data, conversation, accepted)

    @staticmethod
    def _verify_history(data: SessionData, stored: list, history: list[tuple[str, str | None]]) -> tuple:
        if not history or len(history) > len(stored):
            return ()
        accepted: list[tuple[str, str | None]] = []
        for (query, answer), (query_hash, answer_hash) in zip(history, stored[-len(history):]):
            if not hmac.compare_digest(data.digest(query), query_hash):
                return ()
            ok = answer is not None and answer_hash is not None and hmac.compare_digest(data.digest(answer[:MAX_ANSWER_DIGEST]), answer_hash)
            accepted.append((query, answer if ok else None))
        return tuple(accepted)

    def end_chat(self, ticket: ChatTicket, scope: CallScope) -> None:
        with self._lock:
            if ticket.data is not None:
                ticket.data.scopes.discard(scope)

    def chat_alive(self, tokens: Iterable[str], ticket: ChatTicket) -> bool:
        with self._lock:
            return self._alive_locked(tokens, ticket)

    def _alive_locked(self, tokens: Iterable[str], ticket: ChatTicket) -> bool:
        if ticket.data is None:
            return False
        data = self._resolve_locked(tokens, self._clock(), False, ticket.data.public_id).data
        return data is ticket.data and ticket.conversation in data.conversations

    def commit_chat(self, tokens: Iterable[str], ticket: ChatTicket, query: str, answer: str | None) -> bool:
        """같은 세션의 같은 대화가 그대로일 때만 이번 질문·답변의 해시를 남긴다."""
        with self._lock:
            if not self._alive_locked(tokens, ticket):
                return False
            data = ticket.data
            data.conversations[ticket.conversation].append(
                (data.digest(query), None if answer is None else data.digest(answer[:MAX_ANSWER_DIGEST]))
            )
            return True

    def reset_conversation(self, tokens: Iterable[str], conversation: str | None, expected: str | None = None) -> Resolved:
        """새 대화: 그 대화의 해시를 지우고 진행 중인 요청을 취소한다. 이후 그 식별자는 쓸 수 없다."""
        with self._lock:
            found = self._resolve_locked(tokens, self._clock(), True, expected)
            if found.data is not None and conversation:
                self._drop_conversation_locked(found.data, conversation)
            return found

    def _drop_conversation_locked(self, data: SessionData, conversation: str) -> None:
        data.conversations.pop(conversation, None)
        if len(data.reset_ids) < MAX_RETIRED_CONVERSATIONS:
            data.reset_ids.add(conversation)
        for scope in [s for s in data.scopes if s.conversation == conversation]:
            data.scopes.discard(scope)
            self._lock.defer_cancel(scope)  # 잠금을 푼 뒤 취소(잠금 순서)

    # ── 삭제 ─────────────────────────────────────────────
    def delete(self, token: str | None) -> str | None:
        """명시적 세션 종료. 데이터를 지우고, 만료가 아니라 종료로 기록한다. 끝낸 세션의 공개 식별자를 돌려준다."""
        if not token or not is_token(token):
            return None
        key = _key(token)
        with self._lock:
            if key in self._sessions or key in self._tombstones:
                self._close_locked(key, self._clock(), "ended")
        return public_id(token)

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked(self._clock())

    def next_expiry(self) -> float | None:
        """가장 먼저 만료될 세션의 만료 시각(이 저장소의 시계 기준). 세션은 마지막 활동 순서로 놓여 있어 맨 앞만 보면 된다."""
        with self._lock:
            first = next(iter(self._sessions.values()), None)
            return None if first is None else first.last_activity + self.idle_seconds

    def now(self) -> float:
        return self._clock()

    # ── 잠금 안에서만 부르는 내부 함수 ─────────────────────
    def _next_locked(self) -> int:
        self._sequence += 1
        return self._sequence

    def _create_locked(self, now: float) -> tuple[str, SessionData]:
        token = secrets.token_urlsafe(32)
        data = SessionData(last_activity=now, created=self._next_locked(), public_id=public_id(token))
        self._sweep_locked(now)
        while len(self._sessions) >= self.max_sessions:
            # 메모리 상한(C6, 데이터 보존 우선): 만료된 세션은 위에서 이미 정리했다. 남은 것 중 빈 세션만 정리하고,
            # 생활 조건·대화가 있는 세션은 새 빈 세션을 만들려고 지우지 않는다. 정리할 빈 세션이 없으면 새 세션을 거부한다.
            victim = self._victim_locked()
            if victim is None:
                raise SessionStoreFull()
            self._close_locked(victim, now, "evicted")
        self._sessions[_key(token)] = data
        self.changed.set()
        return token, data

    def _victim_locked(self) -> str | None:
        for key, data in self._sessions.items():
            if not data.has_data() and not data.scopes:
                return key
        return None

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
        return Lookup("missing" if reason in ("ended", "merged") else "expired", reason=reason)

    def _resolve_locked(self, tokens: Iterable[str], now: float, touch: bool, expected: str | None = None) -> Resolved:
        tokens = list(tokens)
        moved = self._merge_locked(tokens, now)
        if expected is not None and expected in self._moved:
            expected = self._moved[expected]  # 합쳐진 빈 세션을 기대한 요청은 남은 세션으로 처리한다(데이터가 없던 세션)
        best: tuple[str, SessionData] | None = None
        expired = False
        dead: list[str] = []
        for token in tokens:
            found = self._find_locked(token, now, False)
            if found.data is None:
                dead.append(token)
                expired = expired or found.status == "expired"
            elif expected is not None:
                if found.data.public_id == expected:
                    best = (token, found.data)
            elif best is None or (found.data.saved, -found.data.created) > (best[1].saved, -best[1].created):
                best = (token, found.data)
        # 합친 세션은 끝난 세션으로 알리지 않는다(그 세션에 묶인 탭은 남은 세션으로 옮길 뿐 데이터를 지우지 않는다).
        closed = tuple(dict.fromkeys(public_id(t) for t in dead if public_id(t) not in self._moved))
        if expected is not None and best is None:
            # 기대한 세션이 없다: 끝났거나(만료·종료·정리) 이 브라우저의 것이 아니다. 다른 세션으로 대신하지 않는다.
            closed = tuple(dict.fromkeys((*closed, expected)))
            expired = True
        if best is not None and touch:
            self._find_locked(best[0], now, True)
        return Resolved(best[1] if best else None, expired, tuple(dead), closed=closed, moved=moved)

    def _merge_locked(self, tokens: list[str], now: float) -> tuple[tuple[str, str], ...]:
        """한 요청에 살아 있는 세션 쿠키가 여럿이면(같은 브라우저의 탭들이 동시에 세션을 시작함, C2), 데이터도 진행 중인 요청도 없는
        세션을 남길 세션 하나로 합친다(빈 세션을 닫고 쿠키를 지운다). 데이터가 있는 세션은 합치지 않는다(지우지 않음)."""
        live = []
        for token in tokens:
            found = self._find_locked(token, now, False)
            if found.data is not None:
                live.append((token, found.data))
        if len(live) < 2:
            return ()
        keep = max(live, key=lambda item: (item[1].saved, item[1].has_data(), -item[1].created))
        moved = []
        for token, data in live:
            if data is keep[1] or data.has_data() or data.scopes:
                continue
            self._close_locked(_key(token), now, "merged")
            self._moved[data.public_id] = keep[1].public_id
            moved.append((data.public_id, keep[1].public_id))
        while len(self._moved) > self.max_sessions:
            self._moved.popitem(last=False)
        return tuple(moved)

    def _sweep_locked(self, now: float) -> int:
        # 마지막 활동 순서(오래된 것이 앞)이므로 앞에서부터 만료된 것만 지운다.
        expired = []
        for key, data in self._sessions.items():
            if now - data.last_activity < self.idle_seconds:
                break
            expired.append(key)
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
            data.clear_chat()
            # 이 세션을 쓰던 상담 요청을 취소한다: 아직 시작하지 않은 외부 호출·재시도를 보내지 않고, 진행 중인 연결은 닫는다.
            scopes, data.scopes = data.scopes, set()
            for scope in scopes:
                self._lock.defer_cancel(scope)  # 잠금을 푼 뒤 취소(잠금 순서)
        self._tombstones[key] = (now, reason)
        self._tombstones.move_to_end(key)
        while len(self._tombstones) > self.max_sessions:
            self._tombstones.popitem(last=False)

    # ── 상태(테스트·운영 확인용, 내용은 노출하지 않음) ─────────
    def count(self) -> int:
        with self._lock:
            return len(self._sessions)
