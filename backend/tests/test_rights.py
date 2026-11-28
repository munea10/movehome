"""이전 색인 조각의 권리 미확인 본문 판정(C-1). 조각은 토큰 단위로 잘려 격리 줄의 일부만 담을 수 있다."""
from app.chunking import split_document
from app.rights import allowed_lines, quarantined_text, touches_quarantine

LINE = "① 임차인이 계약갱신요구권을 행사한 경우 임대인은 정당한 사유 없이 거절하지 못합니다(국토교통부 보도자료 인용 합성 문장)."
ALLOWED = ["법제처 설명입니다.", "법제처 설명 둘입니다.", "임대차계약 당사자는 「부동산 거래신고 등에 관한 법률」 제6조의2제1항에 따라 신고합니다."]


def test_whole_line_is_detected():
    assert touches_quarantine(f"[동래구 합성]\n법제처 설명입니다.\n{LINE}", [LINE], ALLOWED)


def test_short_tail_of_split_line_is_detected():
    """긴 줄이 문장·낱말 단위로 나뉘어 다음 조각에 짧은 꼬리만 들어간 경우(이전 필터는 줄 전체 포함만 봐서 통과시켰다)."""
    assert touches_quarantine("[합성]\n없이 거절하지 못합니다(국토교통부 보도자료 인용 합성 문장).\n법제처 설명 둘입니다.", [LINE], ALLOWED)


def test_head_piece_in_overlap_is_detected():
    assert touches_quarantine("[합성]\n법제처 설명입니다.\n① 임차인이 계약갱신요구권을", [LINE], ALLOWED)


def test_unrelated_and_shared_phrases_are_not_flagged():
    """개발 색인 실측 오탐 유형: 법률 이름·흔한 문구가 격리 줄과 겹쳐도, 그 줄이 사용 가능한 줄이면 빼지 않는다."""
    quarantined = "「부동산 거래신고 등에 관한 법률」 제6조의2제1항에 대한 국토교통부 보도자료 FAQ 답변 합성 문장입니다."
    assert not touches_quarantine(f"[합성]\n{ALLOWED[2]}", [quarantined], ALLOWED)
    assert not touches_quarantine("[합성]\n세대주는 이사 후 14일 이내에 전입신고를 해야 합니다.", [LINE], ALLOWED)


def test_real_chunking_of_long_quarantined_line_is_caught_in_every_chunk():
    """실제 분할기로 긴 격리 줄을 여러 조각에 걸치게 만든 뒤, 그 줄의 글자를 담은 조각이 모두 잡히는지."""
    long_line = " ".join(f"보도자료 문장 {i}번은 국토교통부 자료를 옮긴 합성 문장입니다." for i in range(60))
    body = (
        "## 갱신\n법제처 설명입니다.\n[Q&A] 계약갱신요구권\n① " + long_line
        + "\n<출처: 국토교통부 보도자료(2020. 07. 30.)>\n법제처 설명 둘입니다."
    )
    q, ok = quarantined_text(body), allowed_lines(body)
    assert q and all(line not in ok for line in q)
    pieces = split_document("합성", body, lambda t: len(t) // 2)
    assert len(pieces) >= 3
    for piece in pieces:
        has_foreign = any(w in piece.text for w in ("보도자료 문장", "[Q&A]", "<출처: 국토교통부"))
        assert touches_quarantine(piece.text, q, ok) == has_foreign, piece.text[:80]
