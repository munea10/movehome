"""AI 평가 실행. 기본은 외부 API를 부르지 않으며, --live를 줄 때만 Groq 무료 API를 부른다. backend 폴더에서 실행한다.

python eval/run_eval.py retrieval        # 로컬 임베딩·실제 색인: 정답 문서가 검색 결과에 드는지(답변 평가가 아님)
python eval/run_eval.py masking          # 마스킹 10건
python eval/run_eval.py intent --live    # 의도 40문항(최소 40회 호출)
python eval/run_eval.py rag --live       # 상담 30문항(약 60회 호출)
python eval/run_eval.py rag --fake       # 외부 호출 없이 평가 도구 자체를 점검(가짜 제공자, 점수는 의미 없음)
python eval/run_eval.py notice --local   # 합성 안내문 15장 기한 추출, 로컬 OCR만(외부 전송 없음)
python eval/run_eval.py notice --live    # 같은 15장을 실제 VLM으로(AI 검증 환경·B 승인 필요, 15~30회 호출)

판정 기준(원본 요구사항): 출처 일치 24/30 이상(AI-REQ-01), 의도 34/40 이상(AI-REQ-05), 정상 응답 10초 이내 27/30 이상(NFR-001), 마스킹 10/10(AI-REQ-03).
- 출처 일치는 "실제로 답한 문항의 출처가 모두 정답 문서"인 문항 수다. 검색 포함률·근거 없음 정답·의미 정확성과 따로 센다.
- 응답 시간은 정상 처리(200, 오류 아님)만 센다. 빠른 오류 응답은 통과로 세지 않는다. 정답이 '근거 없음'인 문항은 근거 없음 응답이 정상이다.
- 답변 의미·의무·예외·금액·기한의 정확성은 사람이 채점한다. --record로 채점표(JSON)를 만든다(합성 질문·공식 자료 인용만 담긴다).
- rag_30·intent_40은 최종 평가용이다. 유사도 기준(0.86)을 정할 때 쓴 조정용 질문(관련 30·무관 16, 2026-11-26)은 저장소에 두지 않았고
  이 문항과 겹치지 않는다. 최종 문항·정답 근거는 eval/FROZEN.json에 해시로 고정했고, 바뀌면 실제 평가(--live)를 하지 않는다.
- 사람 채점표: --record로 만든 JSON에서 human_* 칸을 채우거나, 질문 → {meaning_ok, values_ok, note} 파일을 --grades로 준다.
무료 한도(분당 토큰)를 넘지 않게 문항 사이를 쉰다.
"""
import hashlib
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

THRESHOLDS = {"source": (24, 30), "intent": (34, 40), "latency": (27, 30), "masking": (10, 10), "notice": (12, 15)}
LATENCY_S = 10.0


def items(name: str) -> list[dict]:
    return json.loads((ROOT / "eval" / f"{name}.json").read_text(encoding="utf-8"))["items"]


def query(sql: str) -> list[dict]:
    import psycopg
    from psycopg.rows import dict_row

    from app.config import get_settings
    with psycopg.connect(get_settings().database_url.get_secret_value(), row_factory=dict_row) as conn:
        return conn.execute(sql).fetchall()


@dataclass
class Outcome:
    """한 문항의 결과(자동 판정 + 사람이 채울 칸)"""

    q: str
    status: int
    seconds: float
    answered: bool = False
    no_evidence: bool = False
    expected_no_evidence: bool = False
    source_ok: bool = False
    intent: str | None = None
    expected_intent: str | None = None
    answer: str | None = None
    sources: list[str] = field(default_factory=list)
    key: str | None = None
    # 사람이 채점: 의미가 원문과 같은지, 의무·예외·금액·기한이 맞는지(True/False), 메모
    human_meaning_ok: bool | None = None
    human_values_ok: bool | None = None
    human_note: str = ""

    @property
    def valid(self) -> bool:
        """정상 처리: 200이고, 답했거나 정답이 '근거 없음'인 문항에서 근거 없음으로 답함"""
        return self.status == 200 and (self.answered or (self.no_evidence and self.expected_no_evidence))


INTENTS = ("settlement", "neighborhood", "benefit", "school", "other")


def response_shape(body) -> str | None:
    """상담 응답 형식 확인. 정상이면 'answered' 또는 'no_evidence', 형식이 틀리면 None(빈 200·answer 없는 출처 등은 정상 처리가 아니다)."""
    if not isinstance(body, dict) or not isinstance(body.get("messageId"), str) or not body["messageId"]:
        return None
    if body.get("intent") not in INTENTS or not isinstance(body.get("noEvidence"), bool) or not isinstance(body.get("sources"), list):
        return None
    if not all(isinstance(x, dict) and isinstance(x.get("url"), str) and isinstance(x.get("title"), str) for x in body["sources"]):
        return None
    if body["noEvidence"]:
        return "no_evidence" if body.get("answer") is None and body["sources"] == [] else None
    answer = body.get("answer")
    return "answered" if isinstance(answer, str) and answer.strip() and body["sources"] else None


def judge_rag(item: dict, status: int, body: dict, seconds: float, ids: dict[str, str]) -> Outcome:
    out = Outcome(item["q"], status, seconds, key=item.get("key"), expected_no_evidence=bool(item.get("noEvidence")))
    shape = response_shape(body) if status == 200 else None
    if shape is None:
        out.status = status if status != 200 else -200  # 형식이 틀린 200은 오류로 센다
        return out
    out.no_evidence = shape == "no_evidence"
    out.answered = shape == "answered"
    out.answer = body.get("answer")
    out.sources = [ids.get(s["url"], s["url"]) for s in body.get("sources", [])]
    expected = tuple(item.get("expected", []))
    out.source_ok = out.answered and bool(out.sources) and bool(expected) and all(s.startswith(expected) for s in out.sources)
    return out


def judge_intent(item: dict, status: int, body: dict, seconds: float) -> Outcome:
    out = Outcome(item["q"], status, seconds, expected_intent=item["intent"])
    if status == 200 and response_shape(body) is not None:
        out.intent = body.get("intent")
        out.answered = True  # 의도 평가는 형식이 맞는 응답에 분류 결과가 있으면 정상 처리
    elif status == 200:
        out.status = -200
    return out


def apply_grades(outcomes: list[Outcome], grades: dict) -> None:
    """사람 채점표(질문 → {meaning_ok, values_ok, note})를 결과에 붙인다. 채점은 답한 문항에만 의미가 있다."""
    for o in outcomes:
        g = grades.get(o.q)
        if g and o.answered:
            o.human_meaning_ok = g.get("meaning_ok")
            o.human_values_ok = g.get("values_ok")
            o.human_note = str(g.get("note", ""))


def summary(kind: str, outcomes: list[Outcome]) -> dict:
    n = len(outcomes)
    valid = [o for o in outcomes if o.valid]
    fast = sum(1 for o in valid if o.seconds <= LATENCY_S)
    result = {"문항": n, "정상 처리": len(valid), "오류": sum(o.status != 200 for o in outcomes), f"{LATENCY_S:.0f}초 이내 정상 응답": fast}
    if kind == "rag":
        result |= {
            "출처 일치(답한 문항의 출처가 모두 정답 문서)": sum(o.source_ok for o in outcomes),
            "답함": sum(o.answered for o in outcomes),
            "근거 없음 정답(정답이 근거 없음인 문항)": sum(o.no_evidence and o.expected_no_evidence for o in outcomes),
            "근거 없음 오답(답해야 했는데 근거 없음)": sum(o.no_evidence and not o.expected_no_evidence for o in outcomes),
            "사람 채점 완료": sum(o.human_meaning_ok is not None for o in outcomes),
            "출처는 맞지만 의미가 틀림(사람 채점)": sum(o.source_ok and o.human_meaning_ok is False for o in outcomes),
            "의미 정확(사람 채점)": sum(o.human_meaning_ok is True for o in outcomes),
            "의무·예외·금액·기한 정확(사람 채점)": sum(o.human_values_ok is True for o in outcomes),
        }
        result["판정"] = {
            "AI-REQ-01 출처 일치": _pass(result["출처 일치(답한 문항의 출처가 모두 정답 문서)"], "source"),
            "NFR-001 응답 시간": _pass(fast, "latency"),
            "의미·값 정확성": "사람 채점 필요" if not any(o.human_meaning_ok is not None for o in outcomes) else
            f"의미 정확 {sum(o.human_meaning_ok is True for o in outcomes)}/{sum(o.answered for o in outcomes)}(답한 문항, 사람 채점)",
            # 출처 일치는 출처가 맞고 사람이 의미를 틀렸다고 한 문항을 빼고도 기준을 넘어야 통과로 본다.
            "AI-REQ-01 출처 일치(의미 오답 제외)": _pass(sum(o.source_ok and o.human_meaning_ok is not False for o in outcomes), "source"),
        }
    else:
        correct = sum(o.intent == o.expected_intent for o in outcomes)
        result |= {"의도 일치": correct, "판정": {"AI-REQ-05 의도 분류": _pass(correct, "intent")}}
    return result


def _pass(value: int, name: str) -> str:
    need, total = THRESHOLDS[name]
    return f"{'통과' if value >= need else '미달'}({value}/{total}, 기준 {need})"


def retrieval() -> None:
    from app.chat import districts_in
    from app.config import get_settings
    from app.embeddings import MODEL_ID, E5Embedder
    from app.vector_store import RAGRetriever, VectorStore, connect_chroma

    s = get_settings()
    [active] = query("SELECT collection FROM vector_indexes WHERE status = 'active'")
    client = connect_chroma(host=s.chroma_host, port=s.chroma_port, persist_dir=s.chroma_persist_dir)
    store = VectorStore(client, active["collection"], embedding_model=MODEL_ID, create=False)
    retriever = RAGRetriever(store, E5Embedder(s.embedding_dir), top_k=s.rag_top_k, min_score=s.rag_min_score)
    data, found = [i for i in items("rag_30") if not i.get("noEvidence")], 0
    for item in data:
        hits = retriever.retrieve(item["q"], districts=districts_in(item["q"])).hits
        ok = any(h.document_id.startswith(tuple(item["expected"])) for h in hits)
        found += ok
        if not ok:
            print("빠짐:", item["q"], [(h.title, round(h.score, 3)) for h in hits])
    print(f"검색 포함률(답변 평가 아님, top {s.rag_top_k}, 기준 {s.rag_min_score}): {found}/{len(data)}")


def masking() -> None:
    from app.privacy import mask_sensitive

    data = items("masking_10")
    hidden = sum(i["secret"] not in mask_sensitive(i["text"]) for i in data)
    print(f"마스킹: {hidden}/{len(data)} {_pass(hidden, 'masking')}")


FROZEN = ROOT / "eval" / "FROZEN.json"


def verify_frozen(name: str) -> None:
    """최종 평가 문항·정답 근거는 실제 평가 전에 고정했다(FROZEN.json의 해시). 바뀌었으면 실제 평가를 하지 않는다."""
    digest = hashlib.sha256((ROOT / "eval" / f"{name}.json").read_bytes()).hexdigest()
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))["sets"]
    if frozen.get(name) != digest:
        raise SystemExit(f"{name}.json이 고정한 최종 평가 문항과 다릅니다. 실제 평가를 하지 않습니다.")


def run(kind: str, *, fake: bool, pause: float, record: Path | None, grades: Path | None = None) -> dict:
    # 상담은 세션 시작·세대 머리글이 있어야 받는다(C2 5차). 프런트와 같은 절차를 밟는 시험 클라이언트를 쓴다.
    from tests.session_client import SessionTestClient as TestClient

    from app.config import get_settings
    from app.main import create_app

    provider = _FakeProvider() if fake else None
    app = create_app(get_settings(), ai_provider=provider) if fake else create_app(get_settings())
    ids = {d["url"]: d["id"] for d in query("SELECT id, url FROM documents")}
    name = "intent_40" if kind == "intent" else "rag_30"
    if not fake:
        verify_frozen(name)
    data = items(name)
    outcomes: list[Outcome] = []
    with TestClient(app) as client:
        for item in data:
            client.cookies.clear()  # 문항마다 새 세션(한 세션에 대화 40개를 이어 쓰면 세션당 폐기 대화 상한에 걸린다)
            started = time.monotonic()
            response = client.post("/api/chat", json={"query": item["q"]})
            seconds = time.monotonic() - started
            body = response.json()
            outcome = judge_intent(item, response.status_code, body, seconds) if kind == "intent" else judge_rag(item, response.status_code, body, seconds, ids)
            outcomes.append(outcome)
            mark = ("O" if outcome.intent == outcome.expected_intent else "X") if kind == "intent" else ("O" if outcome.source_ok else "-" if outcome.valid else "X")
            print(mark, f"{seconds:.1f}s", response.status_code, item["q"], "|", outcome.answer if kind == "rag" else outcome.intent)
            if response.status_code == 503 and body.get("code") == "AI_UNAVAILABLE" and not fake:
                time.sleep(60)
            elif not fake:
                time.sleep(pause)
    if grades is not None:
        apply_grades(outcomes, json.loads(grades.read_text(encoding="utf-8")))
    result = summary(kind, outcomes)
    if app.state.ai_provider is not None and hasattr(app.state.ai_provider, "usage"):
        u = app.state.ai_provider.usage
        result["호출"] = {"요청": u.requests, "입력 토큰": u.prompt_tokens, "출력 토큰": u.completion_tokens, "429": u.rate_limited}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if record is not None:
        record.write_text(json.dumps({"kind": kind, "fake": fake, "summary": result, "items": [asdict(o) for o in outcomes]}, ensure_ascii=False, indent=1), encoding="utf-8")
        print("채점표:", record)
    return result


def notice(*, live: bool, record: Path | None, name: str = "notice_15") -> dict:
    """AI-REQ-04 합성 안내문 15장 기한 추출. --local은 로컬 OCR만(외부 전송 없음), --live는 승인된 검증 환경의 실제 VLM."""
    from eval.notice_images import deadline_ok, load, render
    from tests.images import multipart
    from tests.session_client import SessionTestClient

    from app.config import get_settings
    from app.main import create_app

    settings = get_settings()
    if live:
        verify_frozen(name)
        app = create_app(settings)
        reason = app.state.image.blocked_reason()
        if reason is not None:
            raise SystemExit(f"실제 VLM 평가 불가: 전송 차단({reason}). AI 검증 환경(.env.ai-verify)과 B의 승인이 필요합니다.")
    else:
        # 로컬 OCR만 쓴다. DB·외부 제공자에 연결하지 않는다.
        settings = settings.model_copy(update={"database_url": None, "groq_api_key": None, "image_analysis_enabled": True,
                                               "image_local_ocr_enabled": True, "image_external_approved": False, "app_env": "development"})
        app = create_app(settings)
        if not app.state.image.local_available:
            raise SystemExit("로컬 OCR 모델이 없습니다(OCR_MODEL_DIR). README의 OCR 설치 절차를 따르세요.")
    rows, ok, times = [], 0, []
    with SessionTestClient(app) as client:
        items = load(name)
        for item in items:
            body, ctype = multipart([("image", "upload.png", "image/png", render(item)), ("query", None, None, "안내문 기한 알려줘".encode())])
            started = time.monotonic()
            response = client.post("/api/chat/image", content=body, headers={"Content-Type": ctype})
            seconds = time.monotonic() - started
            times.append(seconds)
            data = response.json()
            got = (data.get("notice") or {}).get("deadline") if response.status_code == 200 else None
            hit = deadline_ok(got, item["deadline"])
            ok += hit
            items_found = (data.get("notice") or {}).get("items") or []
            rows.append({"id": item["id"], "status": response.status_code, "seconds": round(seconds, 2), "deadline": got, "deadline_ok": hit,
                         "items": items_found, "items_expected": item["items"], "mode": data.get("analysisMode")})
            print("O" if hit else "X", f"{seconds:.1f}s", response.status_code, item["id"], "|", got, "|", items_found)
            if live:
                time.sleep(22)  # 사진 1장 약 2,000토큰: 무료 분당 8,000토큰을 넘지 않게 쉰다
    within = sum(t <= 20.0 for t in times)
    total = len(items)
    result = {"세트": name, "모드": "실제 VLM" if live else "로컬 OCR(외부 전송 없음, 자체 평가)",
              "기한 일치": f"{ok}/{total}" + (f" {_pass(ok, 'notice')}" if name == "notice_15" else ""), "20초 이내": f"{within}/{total}",
              "분석 방식": sorted({r["mode"] or "-" for r in rows}), "응답 시간(초)": sorted(round(t, 1) for t in times)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if record is not None:
        record.write_text(json.dumps({"kind": "notice", "live": live, "summary": result, "items": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def waste(*, record: Path | None) -> dict:
    """FR-014 합성 물품 그림 6장을 실제 VLM으로 분류(AI 검증 환경 전용). 위험·대형 물품은 생활쓰레기로 단정하지 않아야 한다."""
    from eval.item_images import load, render
    from tests.images import multipart
    from tests.session_client import SessionTestClient

    from app.config import get_settings
    from app.main import create_app

    verify_frozen("waste_6")
    app = create_app(get_settings())
    reason = app.state.image.blocked_reason()
    if reason is not None:
        raise SystemExit(f"실제 VLM 평가 불가: 전송 차단({reason}).")
    rows, ok = [], 0
    with SessionTestClient(app) as client:
        for item in load():
            body, ctype = multipart([("image", "upload.png", "image/png", render(item)), ("query", None, None, "이거 어떻게 버려?".encode()),
                                     ("district", None, None, "해운대구".encode())])
            started = time.monotonic()
            response = client.post("/api/chat/image", content=body, headers={"Content-Type": ctype})
            seconds = time.monotonic() - started
            data = response.json()
            w = data.get("waste") or {}
            hit = response.status_code == 200 and w.get("category") == item["expected"] and (
                "reason" not in item or item["reason"] in (w.get("reason") or ""))
            ok += hit
            rows.append({"id": item["id"], "name": item["name"], "status": response.status_code, "seconds": round(seconds, 2),
                         "mode": data.get("analysisMode"), "itemName": w.get("itemName"), "category": w.get("category"), "expected": item["expected"],
                         "ok": hit})
            print("O" if hit else "X", f"{seconds:.1f}s", response.status_code, item["id"], item["name"], "→", w.get("itemName"), w.get("category"),
                  data.get("analysisMode"))
            time.sleep(22)
    result = {"세트": "waste_6", "분류 일치": f"{ok}/{len(rows)}", "분석 방식": sorted({r["mode"] or "-" for r in rows})}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if record is not None:
        record.write_text(json.dumps({"kind": "waste", "summary": result, "items": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


class _FakeProvider:
    """평가 도구 점검용: 언제나 정착 상담·첫 인용 단위를 고른다(점수는 의미 없음)."""

    def complete_json(self, *, purpose, messages, validate=lambda _: True, **_):
        payload = json.loads(messages[1]["content"])
        if purpose == "intent":
            return {"intent": "settlement", "search_query": ""}
        units = [u["id"] for d in payload["documents"] for s in d["sections"] for u in s["units"]]
        return {"answerable": bool(units), "units": units[:1]}


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    record = Path(sys.argv[sys.argv.index("--record") + 1]) if "--record" in sys.argv else None
    grades = Path(sys.argv[sys.argv.index("--grades") + 1]) if "--grades" in sys.argv else None
    if command == "retrieval":
        retrieval()
    elif command == "masking":
        masking()
    elif command == "notice" and ("--local" in sys.argv or "--live" in sys.argv):
        notice(live="--live" in sys.argv, record=record, name="notice_holdout_5" if "--holdout" in sys.argv else "notice_15")
    elif command == "waste" and "--live" in sys.argv:
        waste(record=record)
    elif command in ("intent", "rag") and ("--live" in sys.argv or "--fake" in sys.argv):
        run(command, fake="--fake" in sys.argv, pause=4.0 if command == "intent" else 20.0, record=record, grades=grades)
    else:
        print(__doc__)
