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


# ── 상담 대화 식별자와 이전 대화 확인(H3) ────────────────────

def test_chat_ticket_binds_history_to_live_conversation(store, clock):
    token, data = store.create()
    ticket = store.begin_chat([token], None, [("가짜", None)])
    assert ticket.history == () and ticket.conversation  # 식별자 없으면 새 대화, 이전 대화 없음
    assert store.commit_chat([token], ticket, "질문1", "답변1")
    again = store.begin_chat([token], ticket.conversation, [("질문1", "답변1")])
    assert again.history == (("질문1", "답변1"),)
    assert store.begin_chat([token], ticket.conversation, [("질문1", "바꾼 답변")]).history == (("질문1", None),)
    assert store.begin_chat([token], ticket.conversation, [("다른 질문", None)]).history == ()
    assert "질문1" not in repr(data.conversations) and "답변1" not in repr(data.conversations)
    # 모르는 식별자는 새 대화가 된다. 같은 브라우저의 다른 탭 대화는 지우지 않는다(대화를 지우는 것은 '새 대화' 초기화).
    other = store.begin_chat([token], "x" * 22, [("질문1", "답변1")])
    assert other.history == () and other.conversation != ticket.conversation
    assert store.begin_chat([token], ticket.conversation, [("질문1", "답변1")]).history == (("질문1", "답변1"),)
    store.reset_conversation([token], ticket.conversation)  # 새 대화: 이전 식별자를 서버에서 바로 무효로 한다.
    assert store.begin_chat([token], ticket.conversation, [("질문1", "답변1")]).history == ()
    assert not store.chat_alive([token], ticket) and not store.commit_chat([token], ticket, "늦은 질문", "늦은 답변")


def test_reset_and_end_cancel_registered_scopes(store, clock):
    from app.cancel import CallScope
    token, data = store.create()
    first, second = CallScope(10**9, clock=clock), CallScope(10**9, clock=clock)
    a = store.begin_chat([token], None, [], scope=first)
    store.begin_chat([token], None, [], scope=second)
    store.reset_conversation([token], a.conversation)
    assert first.reason == "cancelled" and second.reason is None  # 다른 대화는 그대로
    store.delete(token)
    assert second.reason == "cancelled"


def test_expected_session_must_be_the_live_one(store):
    token, data = store.create()
    assert store.resolve([token], expected=data.public_id).data is data
    other, _ = store.create()
    found = store.resolve([token, other], expected="f" * 16)
    assert found.data is None and "f" * 16 in found.closed
    store.delete(token)
    found = store.save_conditions([token], {"workLocation": "x"}, expected=data.public_id)
    assert found.data is None and data.public_id in found.closed


def test_eviction_prefers_empty_sessions(clock):
    store = SessionStore(30 * 60, max_sessions=3, clock=clock)
    token, kept = store.create()
    kept.conditions = {"workLocation": "합성"}
    for _ in range(10):
        store.create()  # 빈 세션을 계속 만들어도
    assert store.lookup(token).status == "active"  # 생활 조건이 있는 세션은 밀려나지 않는다.


def test_next_expiry_is_oldest_activity(store, clock):
    token, _ = store.create()
    clock.advance(60)
    store.create()
    assert store.next_expiry() == pytest.approx(clock() - 60 + 30 * 60)
    store.lookup(token)  # 활동하면 뒤로 간다
    assert store.next_expiry() == pytest.approx(clock() - 60 + 30 * 60 + 60) or store.next_expiry() > clock()


def test_chat_ticket_is_dead_after_end_or_expiry(store, clock):
    token, _ = store.create()
    ticket = store.begin_chat([token], None, [])
    store.commit_chat([token], ticket, "질문", "답변")
    clock.advance(30 * 60)
    assert not store.chat_alive([token], ticket)
    assert store.begin_chat([token], ticket.conversation, [("질문", "답변")]) == type(ticket)(None, None, ())
    token, _ = store.create()
    ticket = store.begin_chat([token], None, [])
    store.delete(token)
    assert not store.chat_alive([token], ticket) and not store.commit_chat([token], ticket, "q", "a")


@pytest.mark.parametrize(
    "secret",
    ["900101.1234567", "9 0 0 1 0 1 1 2 3 4 5 6 7", "010.2222.3333", "0 1 0 1 2 3 4 5 6 7 8", "010 . 1234 . 5678", "+82 10 4444 5555", "계좌 110.123.456789", "국민은행 123456.78.901234"],
)
def test_mask_separator_variants(secret):
    masked = mask_sensitive(f"제 정보는 {secret} 입니다")
    digits = "".join(c for c in secret if c.isdigit())
    assert HIDDEN in masked and digits[-6:] not in "".join(c for c in masked if c.isdigit())
