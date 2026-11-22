"""Vector Store(COMP-14, ChromaDB)와 RAGRetriever(COMP-09).

- 문서 조각(Chunk)의 임베딩과 메타데이터(문서 ID, 출처 URL, 제공 기관, 지역, 분야, 기준일)를 저장하고 Top-k 유사도 검색을 한다.
- 임베딩은 항상 호출하는 쪽(AIService, COMP-12)이 만들어 넘긴다. Chroma 기본 임베딩 함수(모델 내려받기)는 쓰지 않는다.
- 이번 단계는 테스트용 벡터로 저장·검색만 검증한다. 실제 임베딩 API·문서 수집은 다음 단계다.
"""
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import chromadb
from chromadb.config import Settings as ChromaSettings

logger = logging.getLogger("movehome.vector")

CITY_WIDE = "부산광역시"  # 부산시 전체 대상 문서의 지역 값


@dataclass(frozen=True)
class Chunk:
    id: str
    document_id: str
    text: str
    embedding: Sequence[float]
    title: str
    source_url: str
    provider: str
    region: str  # 구·군 이름 또는 CITY_WIDE
    category: str
    base_date: str | None = None  # ISO 날짜. 모르면 None(메타데이터에서 생략)


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    document_id: str
    text: str
    title: str
    source_url: str
    provider: str
    region: str
    category: str
    base_date: str | None
    score: float  # 코사인 유사도(1에 가까울수록 유사)


class VectorStoreUnavailable(Exception):
    pass


def connect_chroma(*, host: str | None, port: int, persist_dir: str | None) -> chromadb.ClientAPI | None:
    settings = ChromaSettings(anonymized_telemetry=False)  # 외부 사용 통계 전송 끔
    if host:
        return chromadb.HttpClient(host=host, port=port, settings=settings)
    if persist_dir:
        return chromadb.PersistentClient(path=persist_dir, settings=settings)
    return None


class VectorStore:
    def __init__(self, client: chromadb.ClientAPI, collection: str):
        self._client = client
        self._name = collection
        self._collection = None

    def _col(self):
        if self._collection is None:
            try:
                self._collection = self._client.get_or_create_collection(
                    self._name, embedding_function=None, metadata={"hnsw:space": "cosine"}
                )
            except Exception as exc:  # noqa: BLE001 - 연결 오류 종류가 클라이언트 모드마다 다르다.
                raise VectorStoreUnavailable(type(exc).__name__) from exc
        return self._collection

    def ping(self) -> bool:
        try:
            self._client.heartbeat()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("vector_ping_failed type=%s", type(exc).__name__)
            return False

    def upsert(self, chunks: Sequence[Chunk]) -> int:
        if not chunks:
            return 0
        for c in chunks:
            if not c.source_url.startswith(("http://", "https://")):
                raise ValueError("출처 URL은 http(s) 주소여야 합니다.")
            if not all(math.isfinite(v) for v in c.embedding):
                raise ValueError("임베딩에 유한하지 않은 값이 있습니다.")
        self._col().upsert(
            ids=[c.id for c in chunks],
            embeddings=[list(map(float, c.embedding)) for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[_metadata(c) for c in chunks],
        )
        return len(chunks)

    def delete_document(self, document_id: str) -> None:
        self._col().delete(where={"document_id": document_id})

    def count(self) -> int:
        return self._col().count()

    def search(self, embedding: Sequence[float], *, top_k: int = 5, regions: Sequence[str] | None = None, category: str | None = None) -> list[SearchHit]:
        if not 1 <= top_k <= 20:
            raise ValueError("top_k는 1~20 사이여야 합니다.")
        filters = []
        if regions:
            filters.append({"region": {"$in": list(regions)}})
        if category:
            filters.append({"category": category})
        where = None if not filters else filters[0] if len(filters) == 1 else {"$and": filters}
        result = self._col().query(
            query_embeddings=[list(map(float, embedding))], n_results=top_k, where=where,
            include=["documents", "metadatas", "distances"],
        )
        hits: list[SearchHit] = []
        for chunk_id, text, meta, distance in zip(result["ids"][0], result["documents"][0], result["metadatas"][0], result["distances"][0]):
            hits.append(SearchHit(
                chunk_id=chunk_id, document_id=meta["document_id"], text=text, title=meta["title"], source_url=meta["source_url"],
                provider=meta["provider"], region=meta["region"], category=meta["category"], base_date=meta.get("base_date"),
                score=1.0 - float(distance),
            ))
        return hits


def _metadata(c: Chunk) -> dict:
    meta = {
        "document_id": c.document_id, "title": c.title, "source_url": c.source_url,
        "provider": c.provider, "region": c.region, "category": c.category,
    }
    if c.base_date:
        meta["base_date"] = c.base_date
    return meta


class Embedder(Protocol):
    """AIService(COMP-12)의 임베딩 인터페이스. 실제 제공자 어댑터는 AI 연동 단계에서 구현한다."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class Retrieval:
    hits: list[SearchHit]

    @property
    def no_evidence(self) -> bool:
        return not self.hits


class RAGRetriever:
    """질의 임베딩 → Top-k 검색(지역·분야 필터) → 유사도 기준 미달 조각 제외(AI-REQ-01).

    결과가 비면 근거 없음으로 보고 답변을 생성하지 않는다. 기준값(min_score)은 실제 데이터로 평가 후 정한다.
    """

    def __init__(self, store: VectorStore, embedder: Embedder, *, top_k: int = 5, min_score: float = 0.75):
        self.store = store
        self.embedder = embedder
        self.top_k = top_k
        self.min_score = min_score

    def retrieve(self, query: str, *, district: str | None = None, category: str | None = None) -> Retrieval:
        [vector] = self.embedder.embed([query])
        # 구·군을 지정하면 그 구·군 문서와 부산시 전체 문서를 함께 찾는다.
        regions = [district, CITY_WIDE] if district else None
        hits = self.store.search(vector, top_k=self.top_k, regions=regions, category=category)
        return Retrieval([h for h in hits if h.score >= self.min_score])
