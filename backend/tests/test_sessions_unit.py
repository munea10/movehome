"""세션 저장소·대화 맥락·마스킹·비밀번호 해시 단위 테스트."""
import pytest

from app.privacy import HIDDEN, mask_sensitive
from app.security import hash_password, verify_password
from app.sessions import CHAT_CONTEXT_TURNS, SessionStore


def test_chat_context_keeps_last_five_turns(store):
    _, data = store.create()
    for i in range(7):
        data.add_turn(f"질문 {i}", f"답변 {i}", "settlement")
    turns = data.recent_turns()
    assert len(turns) == CHAT_CONTEXT_TURNS == 5
    assert [t.query for t in turns] == [f"질문 {i}" for i in range(2, 7)]


def test_chat_context_masks_and_accepts_text_only(store):
    _, data = store.create()
    data.add_turn("제 번호는 010-1234-5678이고 주민번호 900101-1234567", None)
    turn = data.recent_turns()[0]
    assert "010-1234-5678" not in turn.query and "900101-1234567" not in turn.query
    assert turn.query.count(HIDDEN) == 2
    with pytest.raises(TypeError):
        data.add_turn(b"\x89PNG image bytes", None)  # 사진 원본은 맥락에 넣을 수 없다
    with pytest.raises(TypeError):
        data.add_turn("질문", {"image": b"..."})


def test_clear_chat_keeps_conditions(store):
    _, data = store.create()
    data.conditions = {"workLocation": "서면역"}
    data.add_turn("질문", "답변")
    data.clear_chat()
    assert data.recent_turns() == [] and data.conditions is not None


def test_expiry_clears_chat_context(store, clock):
    token, data = store.create()
    data.add_turn("질문", "답변")
    clock.advance(30 * 60)
    assert store.lookup(token).status == "expired"
    assert data.recent_turns() == []


def test_lookup_without_touch_does_not_extend(store, clock):
    token, _ = store.create()
    clock.advance(20 * 60)
    store.lookup(token, touch=False)
    clock.advance(10 * 60)
    assert store.lookup(token).status == "expired"


def test_tokens_are_random_and_not_stored_in_plain(store):
    tokens = {store.create()[0] for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(t) == 43 for t in tokens)
    assert not any(t in store._sessions for t in tokens)  # 해시 키로만 보관


def test_max_sessions_evicts_oldest(clock):
    small = SessionStore(30 * 60, max_sessions=10, clock=clock)
    first, _ = small.create()
    for _ in range(10):
        small.create()
    assert small.count() == 10
    assert small.lookup(first).status == "expired"


def test_tombstones_expire_after_a_day(store, clock):
    token, _ = store.create()
    clock.advance(30 * 60)
    store.sweep()
    assert store.lookup(token).status == "expired"
    clock.advance(24 * 60 * 60)
    store.sweep()
    assert store.lookup(token).status == "missing"


def test_mask_keeps_dates_amounts_addresses():
    text = "2026-11-22 보증금 1000만원, 해운대구 우동 123-45, 계좌번호: 110-123-456789"
    masked = mask_sensitive(text)
    assert "2026-11-22" in masked and "1000만원" in masked and "123-45" in masked
    assert "110-123-456789" not in masked


def test_password_hash_roundtrip():
    hashed = hash_password("synthetic-pass-123")
    assert hashed.startswith("scrypt$") and "synthetic-pass-123" not in hashed
    assert verify_password("synthetic-pass-123", hashed)
    assert not verify_password("synthetic-pass-124", hashed)
    assert hash_password("synthetic-pass-123") != hashed  # 무작위 salt
    assert not verify_password("x", "plain-text")
    with pytest.raises(ValueError):
        hash_password("short")
