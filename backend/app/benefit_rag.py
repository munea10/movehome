"""혜택 근거 검색(COMP-05 BenefitService + COMP-09 RAGRetriever, FR-010·011, AI-REQ-01·06).

- 색인: DATA-01 혜택 원문(제목·소관·지원 대상·지원 내용·상세·신청 방법·기간·문의처)을 로컬 E5로 임베딩해 **별도 컬렉션**
  (이름 movehome_benefits_…, 메타데이터 scope=benefits)에 넣는다. 정착 상담 컬렉션·vector_indexes·DB는 바꾸지 않는다.
  외부 임베딩 API를 쓰지 않는다. 색인을 만들어도 자동으로 쓰지 않고 BENEFIT_COLLECTION에 이름을 넣어야 쓴다.
- 검색: 질문 → 지역(질문 구·군 + 부산시 전체) 필터 → 유사도 기준 → 현재 DB 행과 버전·지역·원문 링크 대조 →
  정형 조건(구·군·연령대·가구 형태) 후보와 교집합 → 핵심어 확인. 하나라도 어긋난 근거는 버린다.
- 생활 표현(2026-11-29): '축하금·복비·아기 태어나면'처럼 원문에 없는 생활 낱말은 정해 둔 동의어 묶음(_SYNONYMS)으로 원문 낱말과
  맞춘다(주제어 확인 + 원문 낱말을 붙인 질문으로 한 번 더 검색). 유사도 기준은 낮추지 않는다. 다만 주제어가 모두(동의어 포함)
  혜택 제목에 있을 때만 기준보다 TITLE_MARGIN만큼 낮은 점수를 받아들인다(제목 일치가 강한 근거일 때만).
- 답변: LLM이 쓰지 않는다. 금액·기한·자격·신청 방법·문의처는 DB에 저장된 원문 값만 옮기고(목록 카드와 같은 길이 규칙), 수급 여부를 판단하지 않는다.
"""
import hashlib
import json
import logging
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

import psycopg

from app.benefit_notes import apply_end_date, closed_on
from app.chunking import split_document
from app.embeddings import MODEL_ID
from app.grounding import _PARTICLES
from app.privacy import HIDDEN, mask_sensitive
from app.vector_store import CITY_WIDE, Chunk, VectorStore

logger = logging.getLogger("movehome.benefit_rag")

COLLECTION_PREFIX = "movehome_benefits_"
SCOPE = "benefits"
CATEGORY = "benefit"
SOURCE_ID = "DATA-01"
MAX_RESULTS = 3
SEARCH_K = 12
UNKNOWN = "확인된 정보가 없어요. 공식 원문에서 확인해 주세요."
FINAL_CHECK = "최종 자격은 소관 기관에서 확인해야 하며, 금액·기한은 공식 원문을 기준으로 봐 주세요."
# 혜택 질문에 흔한 낱말. 이것만 있으면 주제가 없는 질문(정형 목록으로 답한다)
_GENERIC = frozenset(
    "혜택 지원 지원금 지원사업 사업 받을 받을수 받을 수 받는 받고 있는 있을까요 알려 알려줘 알려주세요 뭐가 뭐 어떤 무엇 무슨 신청 가능한 가능 "
    "종류 목록 전부 모두 전체 있어 있나 있나요 해주세요 해줘 찾아 찾아줘 대상 정책 제도 부산 부산시 부산광역시 가구 1인 일인 혼자 부부 신혼 "
    "자녀 동반 아이 세대 나이 살이 세이 비용 금액 보조금 수당 돈 얼마 얼마예 얼마인가 언제 어떻게 방법 조건 기간 기한 대해 관련 궁금 궁금해요 하나요 되나요 "
    "인가요 건가요 주세요 저 제 저는 제가 우리 구할 구하기 구해 구하는 구할때 때에 받는돈 받으려면 있어요 있을까 나와요".split()
)
# 생활 표현 → 원문 낱말(정밀도 우선: 원문에 실제로 쓰는 낱말만, 넓은 낱말 하나로 묶지 않는다)
_BIRTH = ("출산", "출생", "신생아")
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "축하금": ("축하금", "지원금", "장려금"), "장려금": ("장려금", "지원금", "축하금"),
    "출산": _BIRTH, "출생": _BIRTH, "아기": (*_BIRTH, "영유아"), "신생아": _BIRTH, "태어나면": _BIRTH, "태어난": _BIRTH,
    "낳으면": _BIRTH, "낳은": _BIRTH, "애기": (*_BIRTH, "영유아"),
    "복비": ("중개보수", "중개수수료"), "중개수수료": ("중개보수", "중개수수료"), "복덕방": ("중개보수", "중개수수료"),
    "교통비": ("교통비", "교통", "택시"), "택시비": ("교통비", "택시"),
    "이사": ("이사", "이사비", "이주"), "이사비": ("이사비", "이사", "이주"), "이삿짐": ("이사비", "이사"),
    "월세": ("월세", "임차료", "주거비"), "집세": ("월세", "임차료", "주거비"),
    "어르신": ("어르신", "노인", "고령"), "노인": ("노인", "어르신", "고령"),
    "일자리": ("일자리", "취업", "구직", "고용"), "취업": ("취업", "일자리", "구직"), "구직": ("구직", "취업", "일자리"),
}
TITLE_MARGIN = 0.03
_DISTRICT_WORD = re.compile(r"^(강서|금정|기장|남|동|동래|부산진|북|사상|사하|서|수영|연제|영도|중|해운대)(구|군)?$")
_AGE_WORD = re.compile(r"^\d{1,3}(세|살)?$|^\d{1,3}(세|살)\w*$")


def topic_words(query: str) -> set[str]:
    """질문의 주제어(구·군·나이·가구 형태·일반 낱말 제외). 비면 주제 없는 혜택 목록 질문이다.
    정착 상담의 불용어('이사' 등)는 혜택에서는 주제가 될 수 있어 따로 정한다."""
    words = set()
    for token in re.findall(r"[가-힣A-Za-z0-9]{2,}", query):
        word = _PARTICLES.sub("", token)
        if len(word) >= 2 and not word.isdigit() and word not in _GENERIC and not _DISTRICT_WORD.match(word) and not _AGE_WORD.match(word):
            words.add(word)
    return words


def _mentions(word: str, text: str) -> bool:
    if word in _SYNONYMS:
        return word in text or any(alias in text for alias in _SYNONYMS[word])
    return word in text or (len(word) >= 3 and word[:2] in text)


def on_topic(words: set[str], text: str) -> bool:
    """주제어가 모두(3개 이상이면 하나를 뺀 나머지 이상) 원문에 있어야 한다(생활 표현은 동의어 묶음의 원문 낱말로).
    정밀도 우선(관련 없는 혜택을 근거로 내지 않음)."""
    if not words:
        return True
    hits = sum(_mentions(w, text) for w in words)
    return hits >= (len(words) if len(words) <= 2 else len(words) - 1)


def expanded_query(query: str) -> str | None:
    """생활 표현이 있으면 원문 낱말을 붙인 검색 문장(없으면 None)."""
    extra = [a for w in sorted(topic_words(query)) if w in _SYNONYMS for a in _SYNONYMS[w] if a not in query]
    return f"{query} {' '.join(dict.fromkeys(extra))}" if extra else None


_ROW_SQL = """
SELECT b.id, b.title, b.agency, b.level, d.name AS district, b.target, b.summary, b.content, b.apply_method, b.apply_period, b.contact,
       b.url, b.base_date, b.age_groups, b.household_types
FROM benefits b LEFT JOIN districts d ON d.code = b.district_code
WHERE b.withdrawn_at IS NULL AND b.source_id = %(source)s {extra}
ORDER BY b.id
"""


def current_rows(conn: psycopg.Connection, ids: Sequence[str] | None = None) -> dict[str, dict]:
    """제공 중인 혜택 행(읽기만 함)."""
    extra = "" if ids is None else "AND b.id = ANY(%(ids)s)"
    rows = conn.execute(_ROW_SQL.format(extra=extra), {"source": SOURCE_ID, "ids": list(ids or [])}).fetchall()
    return {r["id"]: r for r in rows}


def region_of(row: dict) -> str:
    return CITY_WIDE if row["level"] == "city" else (row["district"] or "")


def row_version(row: dict) -> str:
    """색인한 원문이 지금 DB 값과 같은지 확인하는 버전. 답에 쓰는 모든 원문 항목을 포함한다."""
    fields = [row[k] for k in ("id", "title", "agency", "level", "district", "target", "summary", "content", "apply_method", "apply_period",
                               "contact", "url")]
    fields.append(row["base_date"].isoformat() if row["base_date"] else None)
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def passage(row: dict) -> str:
    sections = [("지원 대상", row["target"]), ("지원 내용", row["summary"]), ("상세 내용", row["content"]),
                ("신청 방법", row["apply_method"]), ("신청 기간", row["apply_period"]), ("문의처", row["contact"])]
    body = [f"## {row['title']}", f"소관 기관: {row['agency']}"]
    body += [f"## {name}\n{value.strip()}" for name, value in sections if value and value.strip()]
    return "\n".join(body)


def build_chunks(rows: Sequence[dict], embedder) -> list[Chunk]:
    count = (lambda text: embedder.tokenizer.count(text, "passage")) if hasattr(embedder, "tokenizer") else (lambda text: len(text.split()) + 4)
    texts, meta = [], []
    for row in rows:
        region = region_of(row)
        if not region:
            continue  # 구·군을 알 수 없는 구·군 혜택은 지역 필터를 지킬 수 없어 색인하지 않는다
        for piece in split_document(f"{region} 혜택 {row['title']}", passage(row), count):
            texts.append(piece.text)
            meta.append((row, region, piece.index))
    vectors = embedder.embed_passages(texts) if hasattr(embedder, "embed_passages") else embedder.embed(texts)
    return [
        Chunk(f"{row['id']}#{index}", row["id"], text, vector, row["title"], row["url"], row["agency"], region, CATEGORY,
              row["base_date"].isoformat() if row["base_date"] else None, row_version(row))
        for (row, region, index), text, vector in zip(meta, texts, vectors, strict=True)
    ]


def build_index(conn: psycopg.Connection, client, embedder, *, now: datetime) -> tuple[str, int]:
    """새 혜택 컬렉션을 만들고 조각 수를 확인한다. 기존 컬렉션·DB는 바꾸지 않는다. (컬렉션 이름, 조각 수)"""
    rows = list(current_rows(conn).values())
    chunks = build_chunks(rows, embedder)
    name = f"{COLLECTION_PREFIX}e5small_v1_{now:%Y%m%d%H%M%S}_{secrets.token_hex(4)}"
    client.create_collection(name, embedding_function=None, metadata={"hnsw:space": "cosine", "embedding_model": MODEL_ID, "scope": SCOPE})
    store = VectorStore(client, name, embedding_model=MODEL_ID, create=False)
    for start in range(0, len(chunks), 200):
        store.upsert(chunks[start:start + 200])
    if store.count() != len(chunks):
        client.delete_collection(name)  # 이번에 만든 컬렉션만 지운다
        raise RuntimeError("benefit index count mismatch")
    return name, len(chunks)


class BenefitIndexUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Evidence:
    benefit_id: str
    score: float
    row: dict


def open_store(client, collection: str) -> VectorStore:
    """혜택 전용 컬렉션만 연다(정착 상담 컬렉션과 섞이지 않게 이름·scope·모델을 확인)."""
    if not collection.startswith(COLLECTION_PREFIX):
        raise BenefitIndexUnavailable("prefix")
    try:
        col = client.get_collection(collection)
    except Exception as exc:  # noqa: BLE001 - ChromaDB 오류 종류가 다양하다
        raise BenefitIndexUnavailable(type(exc).__name__) from None
    meta = col.metadata or {}
    if meta.get("scope") != SCOPE or meta.get("embedding_model") != MODEL_ID:
        raise BenefitIndexUnavailable("metadata")
    return VectorStore(client, collection, embedding_model=MODEL_ID, create=False)


def search(conn, store: VectorStore, embedder, query: str, district: str, *, min_score: float, allowed: set[str] | None) -> list[Evidence]:
    """질문과 관련된 혜택 근거. allowed: 정형 조건으로 고른 후보 ID(None이면 지역만 제한)."""
    texts = [query] + ([wide] if (wide := expanded_query(query)) else [])
    hits = [h for vector in embedder.embed(texts) for h in store.search(vector, top_k=SEARCH_K, regions=[district, CITY_WIDE], category=CATEGORY)]
    floor = min_score - TITLE_MARGIN
    best: dict[str, object] = {}
    for hit in hits:
        if hit.score >= floor and (hit.document_id not in best or hit.score > best[hit.document_id].score):
            best[hit.document_id] = hit
    if not best:
        return []
    rows = current_rows(conn, list(best))
    words = topic_words(query)
    out: list[Evidence] = []
    for benefit_id, hit in sorted(best.items(), key=lambda kv: -kv[1].score):
        row = rows.get(benefit_id)
        if row is None or hit.doc_version != row_version(row) or hit.region != region_of(row) or hit.source_url != row["url"]:
            logger.warning("benefit_evidence_rejected reason=%s", "withdrawn" if row is None else "stale")
            continue  # 철회·변경된 혜택, 다른 지역·다른 링크로 색인된 조각
        if row["level"] == "district" and row["district"] != district:
            continue
        if allowed is not None and benefit_id not in allowed:
            continue  # 구·군·연령대·가구 형태 정형 조건에 맞지 않는 혜택
        haystack = " ".join(v for v in (row["title"], row["target"], row["summary"], row["content"]) if v)
        if not on_topic(words, haystack):
            continue  # 질문의 주제어가 원문에 없다
        if hit.score < min_score and not (words and all(_mentions(w, row["title"]) for w in words)):
            continue  # 기준 미만은 주제어가 모두 제목에 있을 때만 받아들인다
        out.append(Evidence(benefit_id, hit.score, row))
        if len(out) >= MAX_RESULTS:
            break
    # 접수 기간이 지난 혜택은 뒤로(빼지는 않는다). 같은 상태 안에서는 유사도 순서
    today = _today()
    return sorted(out, key=lambda e: (period_status(e.row["apply_period"], today)[0] == "closed", -e.score))


def _today() -> date:
    from app.routes.benefits import _today as today
    return today()


def period_status(period: str | None, today: date) -> tuple[str, str]:
    """(상태 코드, 표시 문구). 원문 날짜가 명확할 때만 지남·기간 내를 말한다."""
    if closed_on(period, today):
        return "closed", f"접수 기간 지남({apply_end_date(period).isoformat()}까지)"
    if apply_end_date(period) is not None:
        return "open", f"원문 신청 기간 종료일 {apply_end_date(period).isoformat()}"
    if period and "상시" in period:
        return "open", "원문 기준 상시 신청"
    return "unknown", "신청 기간 원문 확인 필요"


def _short(text: str | None, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return UNKNOWN
    if len(text) <= limit:
        return text
    cut = text[: limit + 1].rfind(" ")
    head = re.sub(r"[\s0-9.,~]+$", "", text[: cut if cut > 0 else limit])
    return f"{head} … (상세 원문에서 계속)" if head else "자세한 내용은 상세 원문에서 확인해 주세요."


def compose(evidence: Sequence[Evidence], today: date, scope_text: str) -> str:
    lines = [f"{scope_text} 중 질문과 관련된 공공데이터 원문이 있는 혜택 {len(evidence)}건이에요. 아래는 저장된 원문 그대로이며, 받을 수 있는지 판단한 결과가 아니에요."]
    for e in evidence:
        r = e.row
        _, status = period_status(r["apply_period"], today)
        lines += [
            f"■ {r['title']} ({r['agency']}) · {status}",
            f"- 지원 대상: {_short(r['target'])}",
            f"- 지원 내용: {_short(r['summary'])}",
            f"- 신청 기간: {_short(r['apply_period']) if r['apply_period'] else UNKNOWN}",
            f"- 신청 방법: {_short((r['apply_method'] or '').replace(chr(10), ' / '))}",
            f"- 문의처: {_contact(r['contact'])}",
        ]
    lines.append(FINAL_CHECK)
    # AI 답변 출력 마스킹(AI-REQ-03): 저장 원문은 바꾸지 않고 답변 문장에서만 번호 형식을 가린다(금액·날짜는 유지).
    return mask_sensitive("\n".join(lines))


def _contact(contact: str | None) -> str:
    if not contact:
        return UNKNOWN
    text = mask_sensitive(_short(contact))
    return f"{text} (전화번호는 혜택 상세 화면의 원문에서 확인)" if HIDDEN in text else text


def sources_for(evidence: Sequence[Evidence]) -> list[dict]:
    """혜택마다 저장된 원문 링크(LLM·검색 메타데이터의 링크를 쓰지 않음)."""
    return [{"title": e.row["title"], "provider": f"{e.row['agency']} · 공공데이터포털 DATA-01", "url": e.row["url"],
             "baseDate": e.row["base_date"].isoformat() if e.row["base_date"] else None} for e in evidence]


def consistent(items: Sequence[dict], evidence: Sequence[Evidence], sources: Sequence[dict]) -> bool:
    """반환 목록·근거·출처의 혜택 ID와 링크가 같은 순서로 일치하는지."""
    return ([i["id"] for i in items] == [e.benefit_id for e in evidence]
            and [s["url"] for s in sources] == [e.row["url"] for e in evidence] == [i["url"] for i in items])
