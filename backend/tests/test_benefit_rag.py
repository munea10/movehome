"""혜택 근거 검색(FR-010·011, AI-REQ-01·06). 합성 혜택(가짜 공공데이터 서버)·테스트 전용 스키마·임시 ChromaDB만 쓴다.

임베딩은 단어 해시로 만든 결정적 벡터(모델 파일 불필요)라서 의미 검색 품질이 아니라 연결·검증 규칙을 확인한다.
"""
import hashlib

import pytest
from tests.session_client import SessionTestClient as TestClient
from pydantic import SecretStr

from app import benefit_rag
from app.collectors.benefits import collect
from app.collectors.odcloud import OdcloudClient
from app.embeddings import MODEL_ID
from app.main import create_app
from app.vector_store import VectorStore, connect_chroma
from tests.conftest import make_settings, release_chroma
from tests.fake_odcloud import KEY, FakeOdcloud, item
from tests.test_chat_api import FakeAI, FakeEmbedder

RENT = "월 최대 20만원, 최대 12개월 지원"
ITEMS = [
    item("y1", "부산광역시 동래구", 서비스명="동래구 청년 월세 지원", 지원대상="동래구에 주민등록을 둔 19~34세 무주택 청년", 지원내용=RENT,
         신청기한="2026.01.02~2026.12.31", 전화문의="합성청년과/051-000-0001"),
    item("y2", "부산광역시 사하구", 서비스명="사하구 청년 월세 지원", 지원내용="월 10만원 지원", 신청기한="상시신청"),
    item("y3", "부산광역시 동래구", 서비스명="동래구 청년 월세 한시 지원", 지원내용="월 5만원 지원", 신청기한="2025.01.02~2025.03.31"),
    item("c1", 서비스명="부산 청년 교통비 지원", 지원내용="연 최대 10만원 교통비 환급", 신청기한="상시신청"),
    item("d1", "부산광역시 동래구", 서비스명="동래구 출산 축하금", 지원내용="첫째 50만원", 지원대상="동래구 출산 가정"),
]
CONDITIONS = "동래구 25세 1인 가구"


@pytest.fixture
def benefits(db_conn):
    fake = FakeOdcloud()
    fake.fill(ITEMS)
    collect(db_conn, OdcloudClient(SecretStr(KEY), base_url=fake.url))
    yield
    fake.close()


@pytest.fixture
def chroma(tmp_path):
    yield str(tmp_path / "chroma")
    release_chroma()


@pytest.fixture
def embedder():
    e = FakeEmbedder()
    return e


@pytest.fixture
def indexed(db_conn, benefits, chroma, embedder):
    from datetime import datetime, timezone
    client = connect_chroma(host=None, port=0, persist_dir=chroma)
    # 정착 상담 컬렉션이 이미 있다고 가정: 혜택 색인을 만들어도 바뀌지 않아야 한다.
    settlement = VectorStore(client, "movehome_settlement_existing", embedding_model=MODEL_ID)
    from app.vector_store import Chunk
    settlement.upsert([Chunk("s-0", "s", "전입신고 합성 문서", embedder.vector("전입신고 합성 문서"), "합성", "https://example.org/s", "합성", "전국", "c")])
    name, count = benefit_rag.build_index(db_conn, client, embedder, now=datetime(2026, 11, 28, tzinfo=timezone.utc))
    return client, name, count


@pytest.fixture
def make_api(db_conn, pg_schema, chroma, embedder):
    opened = []

    def make(ai=None, **overrides):
        values = {"database_url": pg_schema[1], "chroma_persist_dir": chroma, "benefit_min_score": 0.05} | overrides
        ai = ai or FakeAI()
        ai.intent = {"intent": "benefit", "search_query": "LLM이 바꾼 조건 해운대구 65세 100만원"}
        client = TestClient(create_app(make_settings(**values), ai_provider=ai, embedder=lambda: embedder))
        client.__enter__()  # 앱 수명주기(DB 연결 풀)를 연다
        opened.append(client)
        return client, ai
    yield make
    for client in opened:
        client.__exit__(None, None, None)


def ask(api, query):
    response = api.post("/api/chat", json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()


def benefit_digest(conn) -> str:
    rows = conn.execute("SELECT id, title, summary, apply_period, url, withdrawn_at FROM benefits ORDER BY id").fetchall()
    return hashlib.sha256(repr(rows).encode()).hexdigest()


# ── 색인 ───────────────────────────────────────────────────

def test_index_is_a_separate_collection_and_changes_nothing_else(db_conn, benefits, chroma, embedder):
    from datetime import datetime, timezone
    client = connect_chroma(host=None, port=0, persist_dir=chroma)
    other = VectorStore(client, "movehome_settlement_existing", embedding_model=MODEL_ID)
    from app.vector_store import Chunk
    other.upsert([Chunk("s-0", "s", "합성", embedder.vector("합성"), "합성", "https://example.org/s", "합성", "전국", "c")])
    before = (benefit_digest(db_conn), db_conn.execute("SELECT count(*) AS n FROM vector_indexes").fetchone()["n"], other.count())
    name, count = benefit_rag.build_index(db_conn, client, embedder, now=datetime(2026, 11, 28, tzinfo=timezone.utc))
    assert name.startswith("movehome_benefits_e5small_v1_20261128") and count == len(ITEMS)
    meta = client.get_collection(name).metadata
    assert meta["scope"] == "benefits" and meta["embedding_model"] == MODEL_ID
    assert (benefit_digest(db_conn), db_conn.execute("SELECT count(*) AS n FROM vector_indexes").fetchone()["n"], other.count()) == before
    stored = VectorStore(client, name, embedding_model=MODEL_ID, create=False).chunk_metadata()
    regions = {m["document_id"]: m["region"] for m in stored.values()}
    assert regions == {"y1": "동래구", "y2": "사하구", "y3": "동래구", "c1": "부산광역시", "d1": "동래구"}
    assert {m["category"] for m in stored.values()} == {"benefit"}


# ── 상담 연결 ─────────────────────────────────────────────

def test_topic_question_returns_db_values_linked_by_id(make_api, indexed, db_conn):
    _, name, _ = indexed
    api, ai = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 알려줘")
    ids = [i["id"] for i in body["result"]["items"]]
    # 다른 구·군(y2)·다른 주제(d1 출산, c1 교통비: '월세' 없음) 제외, 접수 기간이 지난 y3은 맨 뒤(빼지 않음)
    assert ids == ["y1", "y3"] and body["result"]["isCityWideFallback"] is False
    rows = {r["id"]: r for r in db_conn.execute("SELECT id, url, summary, apply_period FROM benefits").fetchall()}
    assert [s["url"] for s in body["sources"]] == [rows[i]["url"] for i in ids] == [i["url"] for i in body["result"]["items"]]
    answer = body["answer"]
    assert RENT in answer and "2026.01.02~2026.12.31" in answer and "접수 기간 지남(2025-03-31까지)" in answer
    assert "051-000-0001" not in answer and "합성청년과/[번호 숨김] (전화번호는 혜택 상세 화면의 원문에서 확인)" in answer
    assert "최종 자격은 소관 기관에서 확인" in answer and "받을 수 있는지 판단한 결과가 아니에요" in answer
    assert "100만원" not in answer and "해운대구" not in answer  # LLM이 만든 문장·값을 쓰지 않는다
    assert ai.purposes() == ["intent"]  # 답변 생성 호출 없음
    assert api.get("/api/benefits/y1").json()["contact"] == "합성청년과/051-000-0001"  # 저장 원문·상세는 그대로


def test_values_match_source_exactly(make_api, indexed, db_conn):
    _, name, _ = indexed
    api, _ = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 금액과 신청 기간")
    for benefit_id in [i["id"] for i in body["result"]["items"]]:
        row = db_conn.execute("SELECT title, summary, apply_period FROM benefits WHERE id = %s", (benefit_id,)).fetchone()
        assert f"■ {row['title']}" in body["answer"] and f"- 지원 내용: {row['summary']}" in body["answer"]
        assert f"- 신청 기간: {row['apply_period']}" in body["answer"]


def test_no_topic_keeps_existing_structured_list(make_api, indexed):
    _, name, _ = indexed
    api, ai = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS}가 받을 수 있는 혜택")
    expected = api.post("/api/benefits", json={"district": "동래구", "ageGroup": "19-34", "householdType": "single"}).json()
    assert body["result"] == expected and "noEvidenceReason" not in body


def test_unrelated_topic_is_no_evidence(make_api, indexed):
    _, name, _ = indexed
    api, _ = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS} 반려동물 장례 지원")
    assert body["noEvidence"] is True and body["answer"] is None and body["sources"] == [] and body["result"] is None
    assert body["noEvidenceReason"] == "no_source"


def test_changed_or_withdrawn_benefit_is_not_used(make_api, indexed, db_conn):
    _, name, _ = indexed
    db_conn.execute("UPDATE benefits SET summary = '월 99만원 지원' WHERE id = 'y1'")  # 테스트 스키마의 합성 행만 바꾼다
    db_conn.execute("UPDATE benefits SET withdrawn_at = now() WHERE id = 'y3'")
    api, _ = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 알려줘")
    ids = [i["id"] for i in body["result"]["items"]] if body["result"] else []
    assert "y1" not in ids and "y3" not in ids and "99만원" not in (body["answer"] or "")


def test_structured_conditions_still_filter_evidence(make_api, indexed, db_conn):
    """정형 조건(구·군·연령대·가구)에서 빠진 혜택은 근거가 있어도 내보내지 않는다."""
    _, name, _ = indexed
    db_conn.execute("UPDATE benefits SET household_types = '{couple}' WHERE id IN ('y1', 'y3')")
    api, _ = make_api(benefit_collection=name)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 알려줘")
    assert not body["result"] or not {"y1", "y3"} & {i["id"] for i in body["result"]["items"]}


@pytest.mark.parametrize("bad_name", ["movehome_settlement_existing", "movehome_benefits_missing", "noscope"])
def test_wrong_collection_falls_back_to_structured_list(make_api, indexed, bad_name):
    client, _, _ = indexed
    if bad_name == "noscope":
        bad_name = "movehome_benefits_noscope"
        VectorStore(client, bad_name, embedding_model=MODEL_ID)  # 이름은 맞지만 scope 메타데이터가 없다
    api, _ = make_api(benefit_collection=bad_name)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 알려줘")
    expected = api.post("/api/benefits", json={"district": "동래구", "ageGroup": "19-34", "householdType": "single"}).json()
    assert body["result"] == expected  # 정착 상담 색인을 혜택 근거로 쓰지 않는다


def test_production_does_not_use_benefit_index(make_api, indexed):
    _, name, _ = indexed
    api, _ = make_api(benefit_collection=name, app_env="production", session_cookie_secure=True, ai_zero_retention_confirmed=True)
    body = ask(api, f"{CONDITIONS} 청년 월세 지원 알려줘")
    expected = api.post("/api/benefits", json={"district": "동래구", "ageGroup": "19-34", "householdType": "single"}).json()
    assert body["result"] == expected


def test_structured_api_works_when_ai_fails(make_api, indexed):
    from app.ai import AIError
    _, name, _ = indexed
    api, ai = make_api(benefit_collection=name)
    ai.intent = AIError("unavailable")
    assert api.post("/api/chat", json={"query": "청년 월세"}).status_code == 503
    assert api.post("/api/benefits", json={"district": "동래구", "ageGroup": "19-34", "householdType": "single"}).status_code == 200
    assert api.get("/api/benefits/y1").json()["summary"] == RENT


def test_topic_words():
    assert benefit_rag.topic_words("동래구 25세 1인 가구가 받을 수 있는 혜택 알려줘") == set()
    assert benefit_rag.topic_words("해운대구 청년 월세 지원 있나요") == {"청년", "월세"}
    assert benefit_rag.topic_words("수영구 이사 비용 지원") == {"이사"}  # 정착 상담 불용어('이사')도 혜택에서는 주제어
    assert benefit_rag.topic_words("출산 축하금은 얼마예요?") == {"출산", "축하금"}


def test_partial_topic_match_is_not_evidence():
    """주제어 일부만 맞는 혜택(예: '반려동물 장례' 질문에 '반려동물 진료비')은 근거로 내지 않는다."""
    words = benefit_rag.topic_words("반려동물 장례 지원")
    assert not benefit_rag.on_topic(words, "사회적약자 반려동물 진료비 지원")
    assert benefit_rag.on_topic(benefit_rag.topic_words("이사 비용 지원"), "부산청년 중개보수 및 이사비 지원")
    assert benefit_rag.on_topic({"청년", "월세", "보증금"}, "청년 월세 한시 지원")  # 셋 이상이면 하나는 빠져도 된다


def test_period_status():
    from datetime import date
    today = date(2026, 11, 28)
    assert benefit_rag.period_status("2025.01.02~2025.03.31", today)[0] == "closed"
    assert benefit_rag.period_status("2026.01.02~2026.12.31", today)[0] == "open"
    assert benefit_rag.period_status("상시신청", today)[0] == "open"
    assert benefit_rag.period_status("예산 소진 시까지", today)[0] == "unknown"
    assert benefit_rag.period_status(None, today)[0] == "unknown"


def test_everyday_words_match_source_terms_without_loosening_unrelated():
    """생활 표현(2026-11-29): 원문에 없는 낱말을 정해 둔 원문 낱말로 맞춘다. 관련 없는 혜택은 여전히 근거가 아니다."""
    assert benefit_rag.on_topic(benefit_rag.topic_words("출산 축하금 있어요?"), "해운대구 출산지원금 지원")
    assert benefit_rag.on_topic(benefit_rag.topic_words("아기 태어나면 받는 돈"), "둘째아 이후 출산지원금 지원")
    assert benefit_rag.on_topic(benefit_rag.topic_words("복비 지원"), "부산청년 중개보수 및 이사비 지원")
    assert benefit_rag.on_topic(benefit_rag.topic_words("임산부 교통비"), "임산부 콜택시 마마콜")
    assert benefit_rag.topic_words("신혼부부 집 구할 때 지원") == {"신혼부부"}  # '구할'은 주제가 아니다
    # 생활 표현이 있어도 다른 주제어가 맞지 않으면 근거가 아니다
    assert not benefit_rag.on_topic(benefit_rag.topic_words("임산부 교통비"), "한부모가족자녀 교통비 지원")
    assert not benefit_rag.on_topic(benefit_rag.topic_words("반려동물 장례 축하금"), "해운대구 출산지원금 지원")
    assert benefit_rag.expanded_query("복비 지원") == "복비 지원 중개보수 중개수수료"
    assert benefit_rag.expanded_query("청년 정장 대여") is None


class _Hit:
    def __init__(self, doc, score, row):
        from app.vector_store import CITY_WIDE
        self.document_id, self.score, self.doc_version = doc, score, benefit_rag.row_version(row)
        self.region, self.source_url = CITY_WIDE, row["url"]


def test_below_threshold_only_when_all_topic_words_are_in_title(monkeypatch):
    """기준(0.86) 미만 점수는 주제어가 모두 제목에 있을 때만, 그것도 TITLE_MARGIN 안에서만 받아들인다(단순 기준 완화 아님)."""
    base = {"agency": "부산광역시", "level": "city", "district": None, "target": "부산 거주 가정", "content": "", "apply_method": "방문",
            "apply_period": "상시신청", "contact": None, "base_date": None, "age_groups": [], "household_types": []}
    rows = {
        "t": base | {"id": "t", "title": "출산지원금 지원", "summary": "출산 가정 지원", "url": "https://example.org/t"},
        "c": base | {"id": "c", "title": "산모 건강관리", "summary": "출산 가정 방문", "url": "https://example.org/c"},
        "f": base | {"id": "f", "title": "출산지원금 추가 지원", "summary": "출산 가정", "url": "https://example.org/f"},
    }
    scores = {"t": 0.845, "c": 0.845, "f": 0.82}

    class Store:
        def search(self, vector, **kw):
            return [_Hit(d, s, rows[d]) for d, s in scores.items()]

    class Emb:
        def embed(self, texts):
            return [[0.0] for _ in texts]

    monkeypatch.setattr(benefit_rag, "current_rows", lambda conn, ids=None: {k: rows[k] for k in (ids or rows)})
    found = [e.benefit_id for e in benefit_rag.search(None, Store(), Emb(), "출산 축하금", "해운대구", min_score=0.86, allowed=None)]
    assert found == ["t"]  # 제목 일치(0.845)만, 본문만 맞는 c·여유 밖 f는 아님
