"""인용 단위 만들기(H1). 서버가 문서 본문에서 완전한 단위를 만든다."""
import pytest

from app.grounding import build_units, covered_by, keywords, relevant


def texts(body):
    return [(u.display(), u.citable) for u in build_units(body)]


def test_line_is_unit_and_decimal_or_date_or_article_is_not_split():
    body = "지원 한도는 1.5만원입니다. 2026. 3. 3.부터 「주민등록법」 제16조제1항에 따릅니다."
    [(text, ok)] = texts(body)
    assert text == body and ok


def test_parenthesised_condition_stays_with_sentence():
    [(text, _)] = texts("세대주는 14일 이내에 신고해야 합니다(정당한 사유가 있는 경우 제외).")
    assert text.endswith("(정당한 사유가 있는 경우 제외).")


@pytest.mark.parametrize("start", ["단, ", "다만, ", "※ 단, ", "(단, ", "- 단, "])
def test_exception_on_next_line_is_attached(start):
    units = build_units(f"과태료는 5만원 이하입니다.\n{start}1회 위반은 경고로 갈음합니다.")
    assert len(units) == 1 and "경고로 갈음" in units[0].text


def test_list_items_carry_their_intro():
    units = build_units("준비물은 다음과 같습니다.\n- 신분증\n- 임대차계약서")
    assert [u.display() for u in units] == ["준비물은 다음과 같습니다.", "준비물은 다음과 같습니다. - 신분증", "준비물은 다음과 같습니다. - 임대차계약서"]


def test_heading_is_context_not_unit():
    [unit] = build_units("## 전입신고 기한\n14일 이내에 신고해야 합니다.")
    assert unit.display() == "[전입신고 기한] 14일 이내에 신고해야 합니다." and unit.section == "전입신고 기한"


def test_table_rows_get_title_and_unit_line_or_are_blocked():
    with_unit = build_units("## 처리수수료\n(단위:천원)\n품 명: 냉장고 | 수수료: 30")
    assert with_unit[0].citable and with_unit[0].display() == "[처리수수료] (단위:천원) 품 명: 냉장고 | 수수료: 30"
    in_header = build_units("## 처리수수료\n품 명: 냉장고 | 수수료(원): 30000")
    assert in_header[0].citable
    in_title = build_units("## 처리수수료(단위: 원)\n품 명: 냉장고 | 수수료: 30000")
    assert in_title[0].citable
    missing = build_units("## 처리수수료\n품 명: 냉장고 | 수수료: 30")
    assert not missing[0].citable and missing[0].reason == "unit-missing"
    counts = build_units("## 주차장\n구분: 노외 | 면수: 215 | 연번: 1")
    assert counts[0].citable  # 개수·번호는 단위가 없어도 뜻이 같다


def test_second_table_does_not_inherit_first_tables_unit():
    body = "## 요금\n(단위:원)\n구분: 1시간 | 요금: 500\n위 요금은 소형차 기준입니다.\n구분: 1일 | 요금: 3000"
    units = build_units(body)
    assert units[0].citable and not units[-1].citable


def test_long_line_split_outside_brackets_and_keeps_exception():
    sentence = "가" * 300 + "입니다."
    body = f"{sentence} 이 경우(다만 예외는 「법」 제1조. 참조) 적용합니다. 단, 예외가 있습니다. " + "나" * 300 + "입니다."
    units = build_units(body)
    assert len(units) >= 2 and any("단, 예외가 있습니다." in u.text and "적용합니다." in u.text for u in units)
    assert all("「법」 제1조. 참조)" in u.text for u in units if "「법」" in u.text)


def test_third_party_quoted_box_is_not_citable():
    body = "## 갱신\n법제처 설명입니다.\n[Q&A] 계약갱신요구권\n① 질문\n☞ 답\n<출처: 국토교통부 보도자료(2020. 07. 30.)>\n법제처 설명 둘."
    units = {u.text: u.citable for u in build_units(body)}
    assert units["법제처 설명입니다."] and units["법제처 설명 둘."]
    assert not units["① 질문"] and not units["☞ 답"]
    one = build_units("신고 대상입니다. / [국토교통부 부동산거래관리시스템 - 자주하는 질문 - 참조]")
    assert not one[0].citable


def test_covered_by_matches_chunk_lines():
    body = "## 제목\n첫째 줄입니다.\n둘째 줄입니다."
    units = build_units(body)
    assert [u.text for u in covered_by(units, body, "[전국 x]\n제목\n둘째 줄입니다.")] == ["둘째 줄입니다."]


def test_relevance_uses_keywords():
    [unit] = build_units("## 대형폐기물\n냉장고 수수료는 3만원입니다.")
    assert relevant("냉장고 버리는 비용", unit, "대형폐기물 수거")
    assert not relevant("여권 발급 준비물", unit, "대형폐기물 수거")
    assert relevant("언제 해야 하나요?", unit, "t")  # 핵심어가 없으면 판단하지 않는다
    assert keywords("전입신고는 언제까지 해야 하나요?") == {"전입신고", "언제까지"} or "전입신고" in keywords("전입신고는 언제까지 해야 하나요?")


# ── 3차 재현(2026-11-27) ─────────────────────────────────────

def test_second_table_after_blank_line_does_not_inherit_unit():
    """Codex 재현: 같은 제목 아래 빈 줄로 나뉜 두 표에서 첫 표의 천원 단위가 두 번째 표까지 이어졌다."""
    body = "## 수수료\n(단위:천원)\n품 명: 냉장고 | 수수료: 30\n\n품 명: 쌀통 | 수수료: 4000"
    first, second = build_units(body)
    assert first.citable and first.context == "(단위:천원)"
    assert not second.citable and second.reason == "unit-missing" and second.context is None


def test_unit_line_belongs_only_to_next_table():
    body = "## 요금\n(단위:원)\n구분: 소형 | 요금: 500\n안내 문장입니다.\n구분: 대형 | 요금: 900\n(단위:천원)\n구분: 특대 | 요금: 3"
    units = [u for u in build_units(body) if "|" in u.text]
    assert [(u.citable, u.context) for u in units] == [(True, "(단위:원)"), (False, None), (True, "(단위:천원)")]


def test_multiple_units_for_multiple_columns_is_ambiguous():
    body = "## 규격\n(단위: 원, kg)\n품목: 쌀 | 가격: 30000 | 무게: 20"
    [row] = build_units(body)
    assert not row.citable and row.reason == "unit-ambiguous"
    body = "## 규격\n품목: 쌀 | 가격(원): 30000 | 무게(kg): 20"
    assert build_units(body)[0].citable  # 칸마다 단위가 있으면 인용 가능


def test_three_line_exception_with_list_stays_together():
    """Codex 재현: 예외 설명이 세 줄이면 세 번째 줄이 떨어져 '동래구 거주자만' 조건 없이 고를 수 있었다."""
    body = "## 신청\n누구나 신청할 수 있습니다.\n단, 다음의 경우에만 지원합니다:\n- 동래구에 주민등록이 된 사람\n- 신청일 현재 거주 중인 사람\n다른 안내입니다."
    units = build_units(body)
    first = units[0]
    assert "동래구에 주민등록이 된 사람" in first.text and "신청일 현재 거주 중인 사람" in first.text
    assert not any(u.text.startswith("- 동래구") for u in units)  # 조건만 따로 고를 수 없다
    assert units[-1].text == "다른 안내입니다."


def test_long_chain_of_conditions_beyond_bound_is_not_citable():
    body = "## 안내\n신청할 수 있습니다.\n" + "\n".join(f"단, 조건 {i}에 해당하면 제외합니다." + "가" * 100 for i in range(20))
    first = build_units(body)[0]
    assert not first.citable and first.reason == "context-too-long"
