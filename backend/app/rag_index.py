"""문서 색인(COMP-09·11·14). 매번 새 컬렉션에 만들고, 모두 확인된 뒤에만 검색 대상으로 바꾼다. 이전 컬렉션은 지우지 않는다.

문서 버전(H5·M1)
- 문서마다 버전 = 본문 해시와 출처 카드에 쓰는 값(제목·제공 기관·이용 조건·URL·지역·분야·기준일)의 해시.
  조각 메타데이터(doc_version)와 색인 기록의 목록(settings.manifest)에 남긴다. 시각의 앞뒤가 아니라 이 값의 일치로 판단한다.
- 활성화: 색인을 만들 때 읽은 문서 목록·버전이 활성화 순간의 현재 문서(철회 포함)와 같을 때만, 같은 트랜잭션에서
  그 행들을 잠근 채(FOR SHARE) 확인하고 바꾼다. 그 사이 바뀌었으면 활성화하지 않는다(기존 활성 색인 유지).
  PostgreSQL과 ChromaDB는 한 트랜잭션을 나누지 못하므로, 컬렉션을 먼저 다 쓰고 다시 열어 확인한 뒤 DB의 활성 기록만 바꾼다.
- 재사용·신규 모두: 예상 문서·조각 ID 집합, 문서별 조각 수, 전체 수, 모델·차원, 조각의 문서 버전, 벡터 값(유한), 설정 버전을 확인한다.
"""
import hashlib
import json
import logging
import math
import struct
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

import psycopg

from app.chunking import HARD_LIMIT, MIN_BREAK_TOKENS, OVERLAP_TOKENS, TARGET_TOKENS, split_document
from app.collectors.documents import NATIONWIDE
from app.embeddings import DIMENSION, MAX_TOKENS, MODEL_ID, E5Embedder
from app.grounding import UNIT_VERSION
from app.rights import service_body, usable
from app.repositories import DocumentRepository, VectorIndexRepository
from app.vector_store import Chunk, VectorStore

logger = logging.getLogger("movehome.index")

INDEX_VERSION = 2  # 2: 조각에 문서 버전, 색인 기록에 문서 목록
SETTINGS = {
    "index_version": INDEX_VERSION, "target_tokens": TARGET_TOKENS, "overlap_tokens": OVERLAP_TOKENS,
    "min_break_tokens": MIN_BREAK_TOKENS, "hard_limit": HARD_LIMIT, "space": "cosine", "unit_version": UNIT_VERSION,
}
_LOCK_ID = 7_201_129
_BATCH = 32


class IndexBuildError(Exception):
    """색인 실패. 검색 대상은 바뀌지 않는다."""


@dataclass(frozen=True)
class IndexResult:
    collection: str
    documents: int
    chunks: int
    dimension: int
    max_tokens: int
    reused: bool


def label(document: dict) -> str:
    return f"{document['district'] or NATIONWIDE} {document['title']}"


def _fields(d: dict) -> list:
    return [d["id"], d["content_sha256"], d["title"], d["provider"], d["license"], d["url"], d["district"], d["category"], str(d["base_date"])]


def document_version(d: dict) -> str:
    return hashlib.sha256(json.dumps(_fields(d), ensure_ascii=False).encode()).hexdigest()


def content_hash(documents: list[dict], settings: dict | None = None) -> str:
    """문서 내용과 조각에 들어가는 메타데이터, 색인 설정이 모두 같을 때만 같은 값(설정은 키 순서와 무관하게)"""
    fields = [_fields(d) for d in documents]
    settings = settings if settings is not None else SETTINGS
    return hashlib.sha256(json.dumps([fields, settings, MODEL_ID], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


_V1_KEYS = ("index_version", "target_tokens", "overlap_tokens", "min_break_tokens", "hard_limit", "space")


def legacy_content_hash(documents: list[dict], settings: dict) -> str:
    """버전 1 색인이 기록한 해시(설정을 처음 만든 순서 그대로 직렬화했다). PostgreSQL jsonb는 키 순서를 바꾸므로 그 순서로 되돌려 계산한다."""
    fields = [_fields(d) for d in documents]
    ordered = {k: settings[k] for k in _V1_KEYS if k in settings} | {k: v for k, v in settings.items() if k not in _V1_KEYS}
    return hashlib.sha256(json.dumps([fields, ordered, MODEL_ID], ensure_ascii=False).encode()).hexdigest()


def plan_chunks(documents: list[dict], count) -> tuple[list[tuple[dict, list]], dict[str, int], int]:
    """임베딩 없이 조각만 나눈다. 같은 문서 버전이면 항상 같은 조각 ID가 나온다."""
    planned, counts, longest = [], {}, 0
    for d in documents:
        pieces = split_document(label(d), d["body"], count)
        if not pieces:
            raise IndexBuildError(f"빈 문서: {d['id']}")
        planned.append((d, pieces))
        counts[d["id"]] = len(pieces)
        longest = max([longest, *(p.tokens for p in pieces)])
    return planned, counts, longest


def chunk_id(d: dict, piece) -> str:
    return f"{d['id']}-{piece.index:03d}-{hashlib.sha256(piece.text.encode()).hexdigest()[:12]}"


def build_chunks(documents: list[dict], embedder: E5Embedder) -> tuple[list[Chunk], dict[str, int], int]:
    planned, counts, longest = plan_chunks(documents, lambda text: embedder.tokenizer.count(text, "passage"))
    chunks: list[Chunk] = []
    for d, pieces in planned:
        vectors = embedder.embed_passages([p.text for p in pieces])
        # zip은 짧은 쪽에 맞춰 조용히 버리므로 먼저 개수·차원·값을 확인한다.
        if len(vectors) != len(pieces) or any(len(v) != DIMENSION or not all(math.isfinite(x) for x in v) for v in vectors):
            raise IndexBuildError(f"임베딩 결과가 조각과 맞지 않습니다: {d['id']}")
        version = document_version(d)
        for piece, vector in zip(pieces, vectors, strict=True):
            chunks.append(Chunk(
                id=chunk_id(d, piece), document_id=d["id"], text=piece.text, embedding=vector, title=d["title"],
                source_url=d["url"], provider=f"{d['provider']} · {d['license']}", region=d["district"] or NATIONWIDE, category=d["category"],
                base_date=d["base_date"].isoformat() if d["base_date"] else None, doc_version=version,
            ))
    if longest > MAX_TOKENS or len({c.id for c in chunks}) != len(chunks):
        raise IndexBuildError("조각 길이 또는 ID 오류")
    return chunks, counts, longest


def build_index(conn: psycopg.Connection, client, embedder: E5Embedder, *, now: datetime, prefix: str = "movehome_settlement", force: bool = False) -> IndexResult:
    """conn은 autocommit·dict_row 연결이어야 한다."""
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (_LOCK_ID,)).fetchone()["ok"]:
        raise IndexBuildError("이미 색인 중입니다.")
    try:
        return _build(conn, client, embedder, now, prefix, force)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


VECTOR_QUANTUM = 1e-4  # cosine 색인은 저장할 때 정규화하므로 비트가 조금 달라진다. 정규화 뒤 1e-4 단위로 맞춰 해시한다.


def _vector_digest(vector) -> str:
    """정규화한 벡터를 1e-4 단위로 반올림한 값의 해시. 저장·읽기의 부동소수점 차이는 같게, 실제로 바꾼 값은 다르게 나온다."""
    norm = math.sqrt(sum(float(x) * float(x) for x in vector)) or 1.0
    return hashlib.sha256(struct.pack(f"<{len(vector)}i", *(round(float(x) / norm / VECTOR_QUANTUM) for x in vector))).hexdigest()[:24]


def _same_vector(a, b) -> bool:
    na = math.sqrt(sum(float(x) * float(x) for x in a)) or 1.0
    nb = math.sqrt(sum(float(x) * float(x) for x in b)) or 1.0
    return len(a) == len(b) and all(abs(float(x) / na - float(y) / nb) <= 1e-5 for x, y in zip(a, b))


def _expected_meta(chunk: Chunk) -> dict:
    from app.vector_store import _metadata
    return _metadata(chunk)


def chunk_manifest(stored: dict[str, tuple[str, dict, list[float]]]) -> dict:
    """저장된 조각마다 본문·메타데이터(제목·출처·문서 버전 포함)·벡터의 해시"""
    return {k: {"text": _digest(text), "meta": _digest(meta), "vector": _vector_digest(vector)} for k, (text, meta, vector) in stored.items()}


def _manifest(documents: list[dict], counts: dict[str, int]) -> dict:
    return {d["id"]: {"version": document_version(d), "chunks": counts[d["id"]]} for d in documents}


def servable(documents: list[dict]) -> list[dict]:
    """색인에 넣을 수 있는 문서: 보류 문서를 빼고, 본문은 권리 미확인 부분을 뺀 서비스 본문으로 바꾼다(C-1).
    분할·임베딩 전에 격리하므로 권리 미확인 본문은 새 색인에 임베딩되지 않는다."""
    return [d | {"body": service_body(d["body"])} if "body" in d else d for d in documents
            if usable(d["id"], d.get("content_sha256"), url=d.get("url"), license=d.get("license"))]


def _build(conn, client, embedder, now, prefix, force) -> IndexResult:
    documents = servable(DocumentRepository(conn).list_active())
    if not documents:
        raise IndexBuildError("색인할 문서가 없습니다.")
    digest = content_hash(documents)
    indexes = VectorIndexRepository(conn)
    active = indexes.active()
    if active and active["content_sha256"] == digest and active["embedding_model"] == MODEL_ID and not force:
        reused = _reusable(conn, client, embedder, active, documents)
        if reused is not None:
            return reused
    collection = f"{prefix}_e5small_v{INDEX_VERSION}_{now:%Y%m%d%H%M%S}_{digest[:8]}"
    index_id = indexes.begin(collection, MODEL_ID, DIMENSION, SETTINGS, digest)
    try:
        chunks, counts, longest = build_chunks(documents, embedder)
        store = VectorStore(client, collection, embedding_model=MODEL_ID)
        for i in range(0, len(chunks), _BATCH):
            store.upsert(chunks[i : i + _BATCH])
        _verify(VectorStore(client, collection, embedding_model=MODEL_ID, create=False), chunks, counts)
        manifest = _manifest(documents, counts)
        stored_manifest = chunk_manifest(VectorStore(client, collection, embedding_model=MODEL_ID, create=False).stored_chunks())
        with conn.transaction():
            # 문서 표 전체를 공유 잠금으로 잡는다(SHARE): 새 문서 삽입·갱신·철회·삭제가 이 트랜잭션이 끝날 때까지 기다린다.
            # 행 잠금(FOR SHARE)만으로는 새 행 삽입을 막지 못한다(Codex 3차). 그 상태에서 읽은 문서 집합이 색인할 때와 같을 때만 활성화한다.
            conn.execute("LOCK TABLE documents IN SHARE MODE")
            current = servable(DocumentRepository(conn).all_current())
            if content_hash(current) != digest:
                raise IndexBuildError("색인하는 동안 문서가 바뀌었습니다. 다시 실행하세요.")
            DocumentRepository(conn).set_chunk_counts(counts)
            conn.execute(
                "UPDATE vector_indexes SET settings = settings || %s::jsonb WHERE id = %s",
                (json.dumps({"manifest": manifest, "chunks": stored_manifest}), index_id),
            )
            indexes.activate(index_id, len(documents), len(chunks))
    except BaseException as exc:
        logger.error("index_failed collection=%s type=%s", collection, type(exc).__name__)
        try:
            indexes.fail(index_id)
        except psycopg.Error:
            logger.error("index_record_failed collection=%s", collection)
        raise
    return IndexResult(collection, len(documents), len(chunks), DIMENSION, longest, False)


def _reusable(conn, client, embedder, active: dict, documents: list[dict]) -> IndexResult | None:
    """활성 색인을 그대로 쓸 수 있는지 조각 단위로 확인한다. 하나라도 다르면 None(새로 만든다)."""
    settings = active.get("settings") or {}
    if settings.get("index_version") != INDEX_VERSION or active["dimension"] != DIMENSION:
        return None
    try:
        store = VectorStore(client, active["collection"], embedding_model=MODEL_ID, create=False)
        stored = store.chunk_metadata()
        vectors_ok = store.vectors_ok(DIMENSION)
        values = store.stored_chunks()
    except Exception as exc:  # noqa: BLE001 - 열 수 없으면 새로 만든다.
        logger.warning("index_reuse_unavailable type=%s", type(exc).__name__)
        return None
    planned, counts, longest = plan_chunks(documents, lambda text: embedder.tokenizer.count(text, "passage"))
    expected = {chunk_id(d, p): (d["id"], document_version(d)) for d, pieces in planned for p in pieces}
    ok = (
        set(stored) == set(expected) and len(stored) == active["chunk_count"] == sum(counts.values())
        and all((m.get("document_id"), m.get("doc_version")) == expected[k] for k, m in stored.items())
        and Counter(m.get("document_id") for m in stored.values()) == Counter(counts)
        and settings.get("manifest") == _manifest(documents, counts) and vectors_ok
        # 실제로 저장된 본문·메타데이터·벡터를 다시 해시해 색인 기록(PostgreSQL)과 대조하고,
        # 본문·메타데이터는 지금 문서로 다시 나눈 기대값과도 대조한다(저장된 해시를 다시 읽어 비교하는 것만으로는 판단하지 않는다).
        and settings.get("chunks") == chunk_manifest(values)
        and all(values[k][0] == text and values[k][1] == meta for k, (text, meta) in _expected_values(planned).items())
    )
    if not ok:
        logger.warning("index_reuse_rejected collection=%s", active["collection"])
        return None
    return IndexResult(active["collection"], active["document_count"], active["chunk_count"], active["dimension"], longest, True)


def _expected_values(planned) -> dict[str, tuple[str, dict]]:
    out = {}
    for d, pieces in planned:
        version = document_version(d)
        for piece in pieces:
            chunk = Chunk(
                id=chunk_id(d, piece), document_id=d["id"], text=piece.text, embedding=[], title=d["title"], source_url=d["url"],
                provider=f"{d['provider']} · {d['license']}", region=d["district"] or NATIONWIDE, category=d["category"],
                base_date=d["base_date"].isoformat() if d["base_date"] else None, doc_version=version,
            )
            out[chunk.id] = (piece.text, _expected_meta(chunk))
    return out


def _verify(store: VectorStore, chunks: list[Chunk], counts: dict[str, int]) -> None:
    """다시 열어 조각 ID 집합, 문서별 조각 수, 전체 수, 문서 버전, 벡터 값, 실제 검색을 확인한다."""
    stored = store.chunk_metadata()
    if set(stored) != {c.id for c in chunks} or len(stored) != len(chunks) or store.count() != len(chunks):
        raise IndexBuildError("저장된 조각이 다릅니다.")
    if Counter(m["document_id"] for m in stored.values()) != Counter(counts) or sum(counts.values()) != len(chunks):
        raise IndexBuildError("문서별 조각 수가 다릅니다.")
    versions = {c.id: c.doc_version for c in chunks}
    if any(m.get("doc_version") != versions[k] for k, m in stored.items()):
        raise IndexBuildError("조각의 문서 버전이 다릅니다.")
    if not store.vectors_ok(DIMENSION):
        raise IndexBuildError("저장된 벡터의 차원이나 값이 맞지 않습니다.")
    expected = {c.id: c for c in chunks}
    for chunk_id, (text, meta, vector) in store.stored_chunks().items():
        c = expected[chunk_id]
        wrong = [name for name, bad in (("본문", text != c.text), ("메타데이터", meta != _expected_meta(c)),
                                        ("벡터", not _same_vector(vector, c.embedding))) if bad]
        if wrong:
            raise IndexBuildError(f"저장된 조각의 {'·'.join(wrong)}이(가) 만든 값과 다릅니다: {chunk_id}")
    for chunk in chunks[:: max(1, len(chunks) // 10)]:
        hits = store.search(chunk.embedding, top_k=3)
        if not any(h.chunk_id == chunk.id and h.source_url == chunk.source_url for h in hits):
            raise IndexBuildError("저장한 조각을 다시 찾지 못했습니다.")
