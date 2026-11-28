"""개인정보 검출·마스킹(AI-REQ-03). 모두 합성 번호다.

검출은 원문과 분리한 검출용 표현(보이지 않는 문자 제거, 모든 유니코드 숫자를 0~9로, 글자·숫자가 아닌 문자는 구분자)에서 하고,
가리는 범위는 원문 위치로 되돌려 정한다.
"""
import json

import pytest

from app.privacy import HIDDEN, find_sensitive, mask_sensitive, mask_tree, sensitive_in_tree

PHONE = "01000000000"
ZW = ["​", "‌", "‍", "⁠", "﻿", "­", "᠎", "͏", "⁡", "‪", "⁦"]
SEPARATORS = ["-", " ", ".", "⎯", "―", "−", "－", "~", "·", "/", "_", "|", "\t", "　", " ", " ", " ", "⁃", "‧", "∙", "•", "⋅", "꞉", "ㅡ"]


def digits(text):
    return "".join(c for c in text if c.isdigit())


def hidden(text, secret_digits):
    masked = mask_sensitive(text)
    return HIDDEN in masked and secret_digits not in digits(masked)


# ── Codex 2차 재현 ─────────────────────────────────────────

@pytest.mark.parametrize(
    "text",
    [
        "010⎯0000⎯0000",
        "제 번호는 010          0000          0000 입니다",
        "010⁠0000⁠0000",
        "010﻿0000﻿0000",
        "0​1​0​0​0​0​0​0​0​0​0",
        "010-0000-0000일 경우 연락 주세요",
        "010 0000 0000일 때",
        "01000000000일까지",
        "문의: 010‌0000‍0000 (담당자)",
    ],
)
def test_codex_second_round_variants_are_masked(text):
    assert hidden(text, "0000")


@pytest.mark.parametrize("sep", SEPARATORS)
@pytest.mark.parametrize("repeat", [1, 3, 12])
def test_any_separator_any_length(sep, repeat):
    text = f"연락처 010{sep * repeat}1234{sep * repeat}5678 으로"
    assert hidden(text, "5678")


@pytest.mark.parametrize("zw", ZW)
def test_invisible_characters_anywhere(zw):
    secret = "010-1234-5678"
    text = "연락 " + zw.join(secret) + " 부탁"
    assert hidden(text, "5678")


@pytest.mark.parametrize(
    "text",
    [
        "０１０－１２３４－５６７８",
        "٠١٠-١٢٣٤-٥٦٧٨",  # 아라비아-인도 숫자
        "𝟎𝟏𝟎-𝟏𝟐𝟑𝟒-𝟓𝟔𝟕𝟖",  # 수학 굵은 숫자
        "⓪①⓪-①②③④-⑤⑥⑦⑧",
        "0⃣1⃣0⃣-1234-5678",  # 숫자 뒤 결합 기호
        "010ㅤ1234ㅤ5678",  # 한글 채움 문자
        "010⠀1234⠀5678",  # 점자 빈칸
    ],
)
def test_unicode_digit_forms(text):
    masked = mask_sensitive(text)
    assert HIDDEN in masked and not any(c.isdigit() for c in masked.replace(HIDDEN, "")) or "5678" not in digits(masked)


@pytest.mark.parametrize(
    "text",
    [
        "주민 900101 ⎯ 1234567", "900101​-​1234567", "9 0 0 1 0 1 - 1 2 3 4 5 6 7", "900101.1234567일 경우",
        "계좌 110⁠123⁠456789", "국민은행 123456 ⎯ 78 ⎯ 901234", "카드 4111 1111 1111 1111", "카드번호 4111-1111-1111-1111",
        "+82 10 1234 5678", "+82-(0)10-1234-5678", "(051) 777 - 8888", "1588 ⎯ 1234",
        "전화 0\n1\n0\n1\n2\n3\n4\n5\n6\n7\n8",
    ],
)
def test_other_formats(text):
    masked = mask_sensitive(text)
    assert HIDDEN in masked, masked


# ── 정상 숫자 보존 ────────────────────────────────────────

@pytest.mark.parametrize(
    "text",
    [
        "2026-11-26까지 14일 이내에 신고합니다.",
        "100,000원 이하의 과태료",
        "5만원 이하, 1.5만원",
        "「주민등록법」 제16조제1항",
        "충렬대로237번길 93",
        "2026. 3. 3. ~ 2026. 11. 30.",
        "5ℓ: 220 | 10ℓ: 430 | 20ℓ: 860 | 50ℓ: 2,150",
        "19:00~22:00",
        "20260201~20261215",
        "전용면적 85㎡ 이하, 보증금 3억원",
        "2026-11-26 14:00",
        "1인당 220 | 430 | 650 | 1000",
        "2026년 3월 14일부터 2026년 11월 30일까지",
        "제1조 제2항 제3호",
        "버스 1001번, 1002번",
        "우편번호 48058",
        "2026.01.02~2026.12.31",
        "신청기간: 2025.01.02 ~ 2025.03.31",
        "2026-01-02~2026-12-31",
    ],
)
def test_normal_numbers_are_kept(text):
    assert mask_sensitive(text) == text


def test_date_range_next_to_numbers_still_masks_numbers():
    masked = mask_sensitive("2025.01.02~2025.03.31 문의 010-1234-5678, 계좌 110-123-456789")
    assert masked.startswith("2025.01.02~2025.03.31") and "5678" not in masked and "456789" not in masked


def test_date_next_to_phone_keeps_date():
    masked = mask_sensitive("2026-11-26 010-1234-5678")
    assert masked.startswith("2026-11-26") and "5678" not in masked


def test_masked_range_maps_to_original_text():
    text = "앞 010​-1234-5678 뒤"
    assert mask_sensitive(text) == f"앞 {HIDDEN} 뒤"
    [(start, end)] = find_sensitive(text)
    assert text[start:end].startswith("010") and text[start:end].endswith("5678")


def test_masking_is_idempotent():
    text = "연락처 010-1234-5678, 계좌 110-123-456789"
    once = mask_sensitive(text)
    assert mask_sensitive(once) == once


def test_tree_masking_and_detection():
    tree = {"question": "010.1234.5678", "history": [{"q": "계좌 110 123 456789"}], "n": 1, "documents": [{"text": "전화 051​777​8888"}]}
    assert sensitive_in_tree(tree)
    masked = mask_tree(tree)
    assert not sensitive_in_tree(masked) and "5678" not in json.dumps(masked) and masked["n"] == 1


def test_evaluation_set_10():
    data = json.loads(open("eval/masking_10.json", encoding="utf-8").read())["items"]
    assert all(i["secret"] not in mask_sensitive(i["text"]) for i in data)


@pytest.mark.parametrize("text", ["010:1234:5678", "연락처 010：1234：5678"])
def test_colon_separated_phone_is_masked(text):
    assert hidden(text, "5678")


@pytest.mark.parametrize("text", ["매주 수요일 18:00 ~ 20:00", "09:00~18:00", "05:10 ~ 21:30, 22:00", "1:1 비율"])
def test_times_are_kept(text):
    assert mask_sensitive(text) == text


@pytest.mark.parametrize("text", ["계​좌 12345678 입니다", "전⁠화 1234 5678", "주‍민 번호 12345678"])
def test_context_words_split_by_invisible_characters(text):
    assert HIDDEN in mask_sensitive(text)


# ── 3차 재현(2026-11-27) ─────────────────────────────────────

@pytest.mark.parametrize("text", ["전화번호 010:12:34:0000", "010:12:34:0000", "연락처 010:1234:0000", "번호 051:12:34:5678"])
def test_colon_split_phone_is_masked(text):
    assert hidden(text, "0000") or hidden(text, "5678")


@pytest.mark.parametrize("text", ["입금액은 100,000,000원입니다", "계좌 이체 금액 1,500,000원", "보증금 100,000,000원을 송금", "카드 결제 12,000원",
                                  "매주 수요일 18:00 ~ 20:00", "운영 09:00~18:00, 문의 시간 13:30"])
def test_amounts_and_times_with_context_words_are_kept(text):
    assert mask_sensitive(text) == text
