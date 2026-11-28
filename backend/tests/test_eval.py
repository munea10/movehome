"""평가 도구의 판정 규칙(실제 AI 호출 없음)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("run_eval", Path(__file__).resolve().parents[1] / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)

IDS = {"https://a": "s01-a-1", "https://b": "d07-b-1"}
ITEM = {"q": "q", "expected": ["s01-a"], "key": "14일"}


def body(no_evidence=False, urls=("https://a",)):  # 형식이 맞는 응답
    return {"messageId": "msg_1", "intent": "settlement", "result": None, "noEvidence": no_evidence, "answer": None if no_evidence else "답",
            "sources": [] if no_evidence else [{"url": u, "title": "t"} for u in urls]}


def test_fast_error_is_not_counted_as_timely_answer():
    outcomes = [run_eval.judge_rag(ITEM, 503, {}, 0.1, IDS) for _ in range(30)]
    s = run_eval.summary("rag", outcomes)
    assert s["10초 이내 정상 응답"] == 0 and s["정상 처리"] == 0 and "미달" in s["판정"]["NFR-001 응답 시간"]


def test_no_evidence_counts_only_when_expected():
    wrong = run_eval.judge_rag(ITEM, 200, body(True), 1.0, IDS)
    right = run_eval.judge_rag(ITEM | {"noEvidence": True, "expected": []}, 200, body(True), 1.0, IDS)
    assert not wrong.valid and right.valid and not right.source_ok


def test_source_must_all_be_expected_and_answer_must_exist():
    assert run_eval.judge_rag(ITEM, 200, body(), 1.0, IDS).source_ok
    assert not run_eval.judge_rag(ITEM, 200, body(urls=("https://a", "https://b")), 1.0, IDS).source_ok
    assert not run_eval.judge_rag(ITEM, 200, body(True), 1.0, IDS).source_ok


def test_threshold_and_human_grading_are_separate():
    outcomes = [run_eval.judge_rag(ITEM, 200, body(), 1.0, IDS) for _ in range(24)] + [run_eval.judge_rag(ITEM, 200, body(urls=("https://b",)), 12.0, IDS) for _ in range(6)]
    s = run_eval.summary("rag", outcomes)
    assert "통과(24/30" in s["판정"]["AI-REQ-01 출처 일치"] and "미달(24/30" in s["판정"]["NFR-001 응답 시간"]
    assert s["판정"]["의미·값 정확성"] == "사람 채점 필요" and s["사람 채점 완료"] == 0


def test_intent_threshold():
    outcomes = [run_eval.judge_intent({"q": "q", "intent": "settlement"}, 200, body(True) | {"intent": "settlement" if i < 34 else "other"}, 1.0) for i in range(40)]
    assert "통과(34/40" in run_eval.summary("intent", outcomes)["판정"]["AI-REQ-05 의도 분류"]


# ── 3차 재현(2026-11-27) ─────────────────────────────────────

def full(body):
    return {"messageId": "msg_1", "intent": "settlement", "result": None} | body


def test_empty_200_is_not_a_normal_response():
    """Codex 재현: 빈 HTTP 200 응답이 정상 처리로 집계됐다."""
    for body in ({}, None, [], {"messageId": "m"}):
        o = run_eval.judge_rag(ITEM, 200, body, 0.1, IDS)
        assert not o.valid and not o.answered
    s = run_eval.summary("rag", [run_eval.judge_rag(ITEM, 200, {}, 0.1, IDS) for _ in range(30)])
    assert s["정상 처리"] == 0 and s["10초 이내 정상 응답"] == 0 and s["오류"] == 30


def test_null_answer_with_sources_is_not_answer_or_source_match():
    """Codex 재현: answer: null과 정답 출처만 있는 응답이 정상 처리·출처 일치에 포함됐다."""
    o = run_eval.judge_rag(ITEM, 200, full({"noEvidence": False, "answer": None, "sources": [{"url": "https://a", "title": "t"}]}), 0.1, IDS)
    assert not o.valid and not o.source_ok
    o = run_eval.judge_rag(ITEM, 200, full({"noEvidence": False, "answer": "  ", "sources": [{"url": "https://a", "title": "t"}]}), 0.1, IDS)
    assert not o.source_ok


def test_human_grades_are_linked_and_wrong_meaning_is_not_a_pass():
    outcomes = [run_eval.judge_rag(ITEM | {"q": f"q{i}"}, 200, full({"noEvidence": False, "answer": "답", "sources": [{"url": "https://a", "title": "t"}]}), 1.0, IDS) for i in range(30)]
    run_eval.apply_grades(outcomes, {f"q{i}": {"meaning_ok": i >= 10, "values_ok": i >= 12} for i in range(30)})
    s = run_eval.summary("rag", outcomes)
    assert s["출처는 맞지만 의미가 틀림(사람 채점)"] == 10 and s["의미 정확(사람 채점)"] == 20
    assert "통과(30/30" in s["판정"]["AI-REQ-01 출처 일치"] and "미달(20/30" in s["판정"]["AI-REQ-01 출처 일치(의미 오답 제외)"]


def test_final_sets_are_frozen():
    for name in ("rag_30", "intent_40", "masking_10"):
        run_eval.verify_frozen(name)
