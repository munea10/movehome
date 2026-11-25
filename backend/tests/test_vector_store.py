"""ChromaDB 실제 저장·검색 테스트. 임베딩은 테스트 전용 결정적 벡터이며 실제 임베딩 API를 호출하지 않는다.

- 내장 영속 모드: 임시 디렉터리에 쓰고 다른 프로세스에서 다시 열어 유지되는지 확인한다.
- HTTP 서버 모드: CHROMA_TEST_HOST가 있을 때만 실행하며 테스트 전용 컬렉션을 만들고 끝나면 그 컬렉션만 지운다.
"""
import hashlib
import json
import math
import os
import secrets
import subprocess
import sys

import pytest
from chromadb.errors import InvalidArgumentError, NotFoundError

from app.vector_store import CITY_WIDE, Chunk, RAGRetriever, VectorStore, VectorStoreIncompatible, connect_chroma

DIM = 64


class TestEmbedder:
    """단어 해시를 벡터로 바꾸는 테스트 전용 임베더(의미 검색 아님)."""

    __test__ = False

    def embed(self, texts):
        out = []
        for text in texts:
            vec = [0.0] * DIM
            for word in text.split():
                h = hashlib.sha256(word.encode()).digest()
                vec[h[0] % DIM] += 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


EMB = TestEmbedder()
DOCS = [
    ("d1", "c1", "전입신고 는 주민센터 에서 14일 이내 신고", "해운대구", "settlement"),
    ("d1", "c2", "전입신고 온라인 정부24 신청 가능", CITY_WIDE, "settlement"),
    ("d2", "c3", "대형 폐기물 배출 스티커 구매 방법", "해운대구", "waste"),
    ("d3", "c4", "전입신고 준비물 신분증 임대차계약서", "수영구", "settlement"),
]


def chunks():
    return [
        Chunk(id=cid, document_id=doc, text=text, embedding=EMB.embed([text])[0], title=f"합성 문서 {doc}",
              source_url=f"https://example.org/{doc}", provider="테스트 기관", region=region, category=cat,
              base_date="2026-11-01" if doc != "d3" else None)
        for doc, cid, text, region, cat in DOCS
    ]


@pytest.fixture
def local_store(tmp_path):
    client = connect_chroma(host=None, port=0, persist_dir=str(tmp_path / "chroma"))
    store = VectorStore(client, "test_docs")
    store.upsert(chunks())
    return store


def test_upsert_count_and_metadata(local_store):
    assert local_store.count() == 4
    hit = local_store.search(EMB.embed(["전입신고 준비물 신분증 임대차계약서"])[0], top_k=1)[0]
    assert hit.chunk_id == "c4" and hit.document_id == "d3" and hit.source_url == "https://example.org/d3"
    assert hit.provider == "테스트 기관" and hit.region == "수영구" and hit.category == "settlement"
    assert hit.base_date is None and hit.score == pytest.approx(1.0, abs=1e-4)


def test_upsert_is_idempotent(local_store):
    local_store.upsert(chunks())
    assert local_store.count() == 4


def test_filters_by_region_and_category(local_store):
    q = EMB.embed(["전입신고"])[0]
    hits = local_store.search(q, top_k=10, regions=["해운대구", CITY_WIDE], category="settlement")
    assert {h.chunk_id for h in hits} == {"c1", "c2"}
    hits = local_store.search(q, top_k=10, category="waste")
    assert [h.chunk_id for h in hits] == ["c3"]


def test_top_k_and_ordering(local_store):
    hits = local_store.search(EMB.embed(["전입신고 온라인 정부24 신청 가능"])[0], top_k=2)
    assert len(hits) == 2 and hits[0].chunk_id == "c2" and hits[0].score >= hits[1].score
    with pytest.raises(ValueError):
        local_store.search(EMB.embed(["x"])[0], top_k=0)


def test_rejects_unsafe_source_url_and_bad_vectors(local_store):
    bad = Chunk("x", "dx", "t", EMB.embed(["t"])[0], "t", "javascript:alert(1)", "p", CITY_WIDE, "c")
    with pytest.raises(ValueError):
        local_store.upsert([bad])
    nan = Chunk("y", "dy", "t", [float("nan")] * DIM, "t", "https://example.org", "p", CITY_WIDE, "c")
    with pytest.raises(ValueError):
        local_store.upsert([nan])


def test_delete_document(local_store):
    local_store.delete_document("d1")
    assert local_store.count() == 2


def _one(base_date=None, embedding=(1.0, 0.0, 0.0)):
    return Chunk("a", "d", "합성", list(embedding), "t", "https://example.org/d", "p", CITY_WIDE, "c", base_date)


def check_index_safety(client, name):
    """실제 색인 전 필수 검증: 기준일 잔존, 거리 방식, 임베딩 모델·차원(기존 컬렉션은 그대로 유지)."""
    store = VectorStore(client, name, embedding_model="model-a")
    store.upsert([_one("2020-01-01")])
    assert store.search([1.0, 0.0, 0.0], top_k=1)[0].base_date == "2020-01-01"
    store.upsert([_one(None)])
    assert store.search([1.0, 0.0, 0.0], top_k=1)[0].base_date is None  # 이전 기준일이 남지 않는다.
    assert store.search([5.0, 0.0, 0.0], top_k=1)[0].score == pytest.approx(1.0, abs=1e-4)  # 크기와 무관한 코사인

    # 다른 모델(모델 미지정 포함)·차원은 명시적으로 거부하고 기존 자료를 바꾸지 않는다.
    for other in ("model-b", None):
        with pytest.raises(VectorStoreIncompatible):
            VectorStore(client, name, embedding_model=other).upsert([_one()])
    same = VectorStore(client, name, embedding_model="model-a")  # 다시 열기
    with pytest.raises(VectorStoreIncompatible):
        same.upsert([_one(embedding=(1.0, 0.0))])
    with pytest.raises(VectorStoreIncompatible):
        same.search([1.0, 0.0], top_k=1)
    with pytest.raises(ValueError):
        same.upsert([_one(), _one(embedding=(1.0, 0.0))])
    assert same.count() == 1


def check_l2_collection_rejected(client, name):
    legacy = client.create_collection(name, embedding_function=None, metadata={"owner": "legacy"})  # 기본 거리 L2
    legacy.upsert(ids=["x"], embeddings=[[3.0, 0.0, 0.0]], documents=["합성"], metadatas=[{"document_id": "d"}])
    store = VectorStore(client, name)
    with pytest.raises(VectorStoreIncompatible):
        store.search([1.0, 0.0, 0.0], top_k=1)
    with pytest.raises(VectorStoreIncompatible):
        store.upsert([_one()])
    again = client.get_collection(name, embedding_function=None)
    assert again.count() == 1 and again.metadata == {"owner": "legacy"}  # 기존 컬렉션은 그대로다.


def check_emptied_collection_keeps_dimension(client, name):
    """문서를 모두 지운 컬렉션은 저장된 벡터가 없어도 처음 차원을 유지한다."""
    VectorStore(client, name, embedding_model="model-a").upsert([_one(embedding=(1.0, 0.0))])
    VectorStore(client, name, embedding_model="model-a").delete_document("d")
    store = VectorStore(client, name, embedding_model="model-a")
    assert store.count() == 0
    with pytest.raises(VectorStoreIncompatible):
        store.upsert([_one(embedding=(1.0, 0.0, 0.0))])
    assert store.count() == 0
    with pytest.raises(VectorStoreIncompatible):
        VectorStore(client, name, embedding_model="model-b").upsert([_one(embedding=(1.0, 0.0))])
    store.upsert([_one(embedding=(0.0, 1.0))])  # 같은 차원은 다시 쓸 수 있다.
    assert store.search([0.0, 1.0], top_k=1)[0].score == pytest.approx(1.0, abs=1e-4)


def test_only_dimension_errors_are_converted(local_store, monkeypatch):
    class Broken:
        message = ""

        def get(self, **kwargs):
            return {"embeddings": []}

        def upsert(self, **kwargs):
            raise InvalidArgumentError(self.message)

    broken = Broken()
    monkeypatch.setattr(local_store, "_col", lambda: broken)
    monkeypatch.setattr(local_store, "_dimension", None)
    for message, expected in (
        ("Collection expecting embedding with dimension of 3, got 2", VectorStoreIncompatible),
        ("Expected metadata to be a non-empty dict", InvalidArgumentError), ("", InvalidArgumentError),
    ):
        broken.message = message
        with pytest.raises(expected):
            local_store.upsert([_one(embedding=(1.0, 0.0))])


def test_index_safety_local(tmp_path):
    client = connect_chroma(host=None, port=0, persist_dir=str(tmp_path / "chroma"))
    check_index_safety(client, "safety")
    check_l2_collection_rejected(client, "legacy_l2")
    check_emptied_collection_keeps_dimension(client, "emptied")


def test_retriever_threshold_and_district_filter(local_store):
    retriever = RAGRetriever(local_store, EMB, top_k=5, min_score=0.6)
    result = retriever.retrieve("전입신고 준비물 신분증 임대차계약서", district="해운대구")
    assert all(h.region in {"해운대구", CITY_WIDE} for h in result.hits)  # 수영구 문서 제외
    exact = retriever.retrieve("전입신고 온라인 정부24 신청 가능", district="해운대구")
    assert exact.hits and exact.hits[0].chunk_id == "c2"
    unrelated = retriever.retrieve("맛집 날씨 추천")
    assert unrelated.no_evidence  # 유사도 기준 미달 → 근거 없음


PERSIST_SCRIPT = """
import json, sys
import chromadb
from chromadb.config import Settings
c = chromadb.PersistentClient(path=sys.argv[1], settings=Settings(anonymized_telemetry=False))
col = c.get_or_create_collection("persist_check", embedding_function=None, metadata={"hnsw:space": "cosine"})
if sys.argv[2] == "write":
    col.upsert(ids=["p1"], embeddings=[[0.1] * 8], documents=["합성 문서"], metadatas=[{"source_url": "https://example.org/p1"}])
print(json.dumps({"count": col.count(), "meta": col.get(ids=["p1"])["metadatas"]}, ensure_ascii=False))
"""


def test_persistence_across_processes(tmp_path):
    path = str(tmp_path / "persist")
    run = lambda mode: json.loads(subprocess.run([sys.executable, "-c", PERSIST_SCRIPT, path, mode], check=True, capture_output=True, text=True).stdout)
    assert run("write")["count"] == 1
    again = run("read")  # 새 프로세스에서 다시 열기
    assert again["count"] == 1 and again["meta"][0]["source_url"] == "https://example.org/p1"


@pytest.mark.skipif(not os.environ.get("CHROMA_TEST_HOST"), reason="CHROMA_TEST_HOST가 없어 HTTP 서버 테스트를 건너뜁니다.")
def test_index_safety_http():
    client = connect_chroma(host=os.environ["CHROMA_TEST_HOST"], port=int(os.environ.get("CHROMA_TEST_PORT", "8001")), persist_dir=None)
    name = f"test_{secrets.token_hex(4)}"
    try:
        check_index_safety(client, name)
        check_l2_collection_rejected(client, f"{name}_l2")
        check_emptied_collection_keeps_dimension(client, f"{name}_empty")
    finally:
        for created in (name, f"{name}_l2", f"{name}_empty"):
            try:
                client.delete_collection(created)  # 이 테스트가 만든 컬렉션만 지운다.
            except NotFoundError:
                pass


@pytest.mark.skipif(not os.environ.get("CHROMA_TEST_HOST"), reason="CHROMA_TEST_HOST가 없어 HTTP 서버 테스트를 건너뜁니다.")
def test_http_server_store_and_search():
    host = os.environ["CHROMA_TEST_HOST"]
    port = int(os.environ.get("CHROMA_TEST_PORT", "8001"))
    name = f"test_{secrets.token_hex(4)}"
    client = connect_chroma(host=host, port=port, persist_dir=None)
    store = VectorStore(client, name)
    try:
        assert store.ping()
        store.upsert(chunks())
        assert store.count() == 4
        hits = store.search(EMB.embed(["대형 폐기물 배출 스티커 구매 방법"])[0], top_k=1, regions=["해운대구"])
        assert hits[0].chunk_id == "c3"
    finally:
        client.delete_collection(name)
