"""Vector Store(COMP-14, ChromaDB)와 RAGRetriever(COMP-09).

- 문서 조각(Chunk)의 임베딩과 메타데이터(문서 ID, 출처 URL, 제공 기관, 지역, 분야, 기준일)를 저장하고 Top-k 유사도 검색을 한다.
- 임베딩은 항상 호출하는 쪽(AIService, COMP-12)이 만들어 넘긴다. Chroma 기본 임베딩 함수(모델 내려받기)는 쓰지 않는다.
- 이번 단계는 테스트용 벡터로 저장·검색만 검증한다. 실제 임베딩 API·문서 수집은 다음 단계다.
"""
import logging
import math
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

import chromadb
from chromadb.config import Settings as ChromaSettings
from chromadb.errors import InvalidArgumentError, NotFoundError

logger = logging.getLogger("movehome.vector")

# ChromaDB 1.5.9: "Collection expecting embedding with dimension of 3, got 2"
_DIMENSION_ERROR = re.compile(r"expecting embedding with dimension of (\d+), got (\d+)")

CITY_WIDE = "부산광역시"  # 부산시 전체 대상 문서의 지역 값
NATIONWIDE = "전국"  # 중앙정부 보충 자료의 지역 값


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
    base_date: str | None = None  # ISO 날짜. 모르면 None
    doc_version: str = ""  # 이 조각을 만든 문서 버전(rag_index.document_version). 비면 버전 정보가 없는 이전 색인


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
    doc_version: str = ""


class VectorStoreUnavailable(Exception):
    pass


class VectorStoreIncompatible(Exception):
    """기존 컬렉션의 거리 방식·임베딩 모델·차원이 맞지 않음. 기존 컬렉션은 지우거나 바꾸지 않고, 새 이름(버전)의 컬렉션을 쓴다."""


def connect_chroma(*, host: str | None, port: int, persist_dir: str | None) -> chromadb.ClientAPI | None:
    settings = ChromaSettings(anonymized_telemetry=False)  # 외부 사용 통계 전송 끔
    if host:
        return chromadb.HttpClient(host=host, port=port, settings=settings)
    if persist_dir:
        return chromadb.PersistentClient(path=persist_dir, settings=settings)
    return None


class VectorStore:
    def __init__(self, client: chromadb.ClientAPI, collection: str, *, embedding_model: str | None = None, create: bool = True):
        """embedding_model: 벡터를 만든 모델 이름(제공자·버전 포함). 컬렉션에 기록하고 다른 모델의 벡터가 섞이지 않게 한다."""
        self._client = client
        self._name = collection
        self._model = embedding_model
        self._create = create  # False면 이미 있는 컬렉션만 연다(검색이 빈 컬렉션을 만들지 않게 한다).
        self._collection = None
        self._dimension: int | None = None

    def _col(self):
        if self._collection is None:
            try:
                collection = self._open()
                space = ((collection.configuration_json or {}).get("hnsw") or {}).get("space")
                model = (collection.metadata or {}).get("embedding_model")
            except Exception as exc:  # noqa: BLE001 - 연결 오류 종류가 클라이언트 모드마다 다르다.
                raise VectorStoreUnavailable(type(exc).__name__) from exc
            # 점수는 1 - 코사인 거리이므로 L2 등 다른 거리의 컬렉션에서는 값이 틀린다(기존 컬렉션의 거리는 나중에 바꿀 수 없다).
            if space != "cosine":
                raise VectorStoreIncompatible(f"컬렉션의 거리 방식({space})이 cosine이 아닙니다. 새 컬렉션 이름을 사용하세요.")
            if model != self._model:
                raise VectorStoreIncompatible(f"컬렉션의 임베딩 모델({model})이 현재 모델({self._model})과 다릅니다. 새 컬렉션 이름을 사용하세요.")
            self._collection = collection
        return self._collection

    def _open(self):
        try:
            # 이미 있으면 설정을 바꾸지 않고 그대로 연다.
            return self._client.get_collection(self._name, embedding_function=None)
        except NotFoundError:
            if not self._create:
                raise
            metadata = {"hnsw:space": "cosine"} | ({"embedding_model": self._model} if self._model else {})
            return self._client.get_or_create_collection(self._name, embedding_function=None, metadata=metadata)

    @contextmanager
    def _dimension_errors(self) -> Iterator[None]:
        """문서를 모두 지운 컬렉션도 처음 정해진 차원을 유지하지만 저장된 벡터로는 알 수 없다. 서버의 차원 불일치 오류만 공통 오류로 바꾼다."""
        try:
            yield
        except InvalidArgumentError as exc:
            found = _DIMENSION_ERROR.search(str(exc))
            if not found or found.group(1) == found.group(2):
                raise  # 다른 입력 오류는 그대로 알린다.
            raise VectorStoreIncompatible(
                f"임베딩 차원({found.group(2)})이 컬렉션 차원({found.group(1)})과 다릅니다. 새 컬렉션 이름을 사용하세요."
            ) from exc

    def _check_dimension(self, size: int) -> None:
        if self._dimension is None:
            stored = self._col().get(limit=1, include=["embeddings"])["embeddings"]
            self._dimension = len(stored[0]) if len(stored) else None
        if size == 0 or (self._dimension is not None and size != self._dimension):
            raise VectorStoreIncompatible(f"임베딩 차원({size})이 컬렉션 차원({self._dimension})과 다릅니다. 새 컬렉션 이름을 사용하세요.")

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
            if len(c.embedding) != len(chunks[0].embedding):
                raise ValueError("한 번에 저장하는 임베딩의 차원이 서로 다릅니다.")
        self._check_dimension(len(chunks[0].embedding))
        with self._dimension_errors():
            self._col().upsert(
                ids=[c.id for c in chunks],
                embeddings=[list(map(float, c.embedding)) for c in chunks],
                documents=[c.text for c in chunks],
                metadatas=[_metadata(c) for c in chunks],
            )
        return len(chunks)

    def delete_document(self, document_id: str) -> None:
        self._col().delete(where={"document_id": document_id})

    def document_ids(self) -> set[str]:
        return set(self.chunk_documents().values())

    def chunk_documents(self) -> dict[str, str]:
        """조각 ID → 문서 ID"""
        return {chunk_id: meta["document_id"] for chunk_id, meta in self.chunk_metadata().items()}

    def chunk_metadata(self) -> dict[str, dict]:
        """조각 ID → 메타데이터"""
        found = self._col().get(include=["metadatas"])
        return dict(zip(found["ids"], found["metadatas"], strict=True))

    def stored_chunks(self) -> dict[str, tuple[str, dict, list[float]]]:
        """조각 ID → (저장된 본문, 메타데이터, 벡터). 무결성 확인용(실제로 저장된 값)."""
        found = self._col().get(include=["documents", "metadatas", "embeddings"])
        return {
            chunk_id: (text, meta, [float(x) for x in vector])
            for chunk_id, text, meta, vector in zip(found["ids"], found["documents"], found["metadatas"], found["embeddings"], strict=True)
        }

    def vectors_ok(self, dimension: int) -> bool:
        """저장된 모든 벡터의 차원이 맞고 값이 유한한지"""
        found = self._col().get(include=["embeddings"])
        return all(len(v) == dimension and all(math.isfinite(float(x)) for x in v) for v in found["embeddings"])

    def count(self) -> int:
        return self._col().count()

    def search(self, embedding: Sequence[float], *, top_k: int = 5, regions: Sequence[str] | None = None, category: str | None = None) -> list[SearchHit]:
        if not 1 <= top_k <= 20:
            raise ValueError("top_k는 1~20 사이여야 합니다.")
        self._check_dimension(len(embedding))
        filters = []
        if regions:
            filters.append({"region": {"$in": list(regions)}})
        if category:
            filters.append({"category": category})
        where = None if not filters else filters[0] if len(filters) == 1 else {"$and": filters}
        with self._dimension_errors():
            result = self._col().query(
                query_embeddings=[list(map(float, embedding))], n_results=top_k, where=where,
                include=["documents", "metadatas", "distances"],
            )
        hits: list[SearchHit] = []
        for chunk_id, text, meta, distance in zip(result["ids"][0], result["documents"][0], result["metadatas"][0], result["distances"][0]):
            hits.append(SearchHit(
                chunk_id=chunk_id, document_id=meta["document_id"], text=text, title=meta["title"], source_url=meta["source_url"],
                provider=meta["provider"], region=meta["region"], category=meta["category"], base_date=meta.get("base_date") or None,
                score=1.0 - float(distance), doc_version=meta.get("doc_version") or "",
            ))
        return hits


def _metadata(c: Chunk) -> dict:
    return {
        "document_id": c.document_id, "title": c.title, "source_url": c.source_url,
        "provider": c.provider, "region": c.region, "category": c.category,
        # upsert는 메타데이터를 합치므로 생략하면 이전 기준일이 남는다. 모르면 빈 값으로 덮어쓴다(읽을 때 None).
        "base_date": c.base_date or "",
        "doc_version": c.doc_version,
    }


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

    def retrieve(self, query: str, *, district: str | None = None, districts: Sequence[str] = (), category: str | None = None) -> Retrieval:
        [vector] = self.embedder.embed([query])
        named = [district] if district else list(districts)
        # 구·군을 지정하면 그 구·군 문서와 부산시 전체·전국 공통 문서를 함께 찾는다.
        regions = [*named, CITY_WIDE, NATIONWIDE] if named else None
        hits = self.store.search(vector, top_k=self.top_k, regions=regions, category=category)
        return Retrieval([h for h in hits if h.score >= self.min_score])
