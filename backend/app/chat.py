"""상담 흐름(COMP-03 ChatOrchestrator, COMP-04 SettlementQAService, FR-001~005).

질문 마스킹 → 지역 판정(부산 밖이면 범위 밖) → 의도 분류 → 정착 상담: 로컬 임베딩·검색 → 문서 버전 확인 → 인용 단위 선택 → 확인 → 출력
/ 혜택: 정형 조회 / 그 밖: 안내
- 서버는 대화 원문을 저장하지 않는다. 이전 대화는 세션에 남은 해시와 맞는 것만(라우터가 확인) 이번 요청에 쓴다.
- 한 요청은 CallScope 하나로 마감(30초)·취소(세션 종료·대화 초기화)를 관리한다. 외부 호출·재시도·검색·답변 구성 전에 확인한다.
- 근거 문서는 검색 결과 채택, 생성 요청 직전(재시도 포함), 답 반환 직전에 현재 문서 버전과 다시 맞춰 본다.
"""
import logging
import re
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace

from app import benefit_rag
from app.ai import AIError, AIService, ContextDoc, ContextUnit, HistoryTurn
from app.cancel import CallScope, Cancelled, WorkPool
from app.config import Settings
from app.db import Database
from app.embeddings import MODEL_ID, E5Embedder, EmbeddingUnavailable, TextTooLong
from app.errors import ApiError
from app.grounding import Unit, build_units, covered_by, relevant
from app.privacy import HIDDEN, mask_sensitive
from app.rag_index import document_version, legacy_content_hash
from app.regions import analyze
from app.rights import allowed_lines, quarantined_text, service_body, touches_quarantine, usable
from app.repositories import BenefitRepository, DataSourceRepository, DocumentRepository, VectorIndexRepository
from app.routes.benefits import SOURCE_ID as BENEFIT_SOURCE
from app.routes.benefits import list_for
from app.schemas import AGE_GROUPS
from app.vector_store import NATIONWIDE, RAGRetriever, SearchHit, VectorStore, VectorStoreIncompatible, VectorStoreUnavailable

logger = logging.getLogger("movehome.chat")

NATIONWIDE_ONLY = "__nationwide_only__"  # 지역을 알 수 없을 때: 구·군 문서를 빼고 전국 공통 자료만 찾는다.
DEADLINE_S = 30.0  # 프론트의 상담 제한 시간(35초)보다 짧게 끝낸다.
HISTORY_TURNS = 5
MAX_SEARCH_QUERY = 300
ANSWER_HEADER = "공식 자료에서 질문과 관련된 부분을 원문 그대로 옮겼어요. 자세한 조건은 출처 원문에서 확인해 주세요."

_CONTROL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\x7f\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u2069\\ufeff]")


def clean_text(text: str) -> str:
    """번호를 먼저 가리고(보이지 않는 문자도 검출에 반영) 그 뒤 보이지 않는 제어·방향 문자를 지운다."""
    return _CONTROL.sub("", unicodedata.normalize("NFC", mask_sensitive(text))).strip()


# ── 질문에 직접 적힌 값만 읽는다(추정하지 않음) ─────────────────

def districts_in(text: str) -> list[str]:
    return analyze(text).districts


def outside_busan(text: str) -> bool:
    return analyze(text).outside


_AGE = re.compile(r"(?<![\d~\-])(\d{1,3})\s*(?:세|살)(?!\s*(?:이상|이하|미만|~|-|부터|까지))")
_AGE_RANGES = ((0, 18), (19, 34), (35, 49), (50, 64), (65, 120))
_HOUSEHOLDS = (
    ("single", re.compile(r"1인\s*가구|일인\s*가구|혼자\s*(?:사|살|거주)")),
    ("couple", re.compile(r"부부(?!\s*(?:와|및)?\s*자녀)|신혼")),
    ("with-children", re.compile(r"자녀\s*동반|자녀가\s*있|아이(?:가|를)\s*(?:있|키우)|다자녀|한부모")),
)


def search_text(text: str) -> str:
    """검색용 문장. 가린 번호가 든 문장은 질문과 무관한 소개일 때가 많아 검색을 흐리므로 뺀다(남는 문장이 없으면 표시만 지운다)."""
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+|\n+", text) if p.strip()]
    kept = " ".join(p for p in parts if HIDDEN not in p)
    return kept or re.sub(r"\s+", " ", text.replace(HIDDEN, " ")).strip() or text


def age_group_in(text: str) -> str | None:
    ages = {int(a) for a in _AGE.findall(text)}
    if len(ages) != 1:
        return None
    age = ages.pop()
    return next((code for code, (low, high) in zip(AGE_GROUPS, _AGE_RANGES) if low <= age <= high), None)


def household_in(text: str) -> str | None:
    found = [code for code, pattern in _HOUSEHOLDS if pattern.search(text)]
    if found and found[-1] == "with-children":
        return "with-children"
    return found[0] if len(found) == 1 else None


# ── 응답 ───────────────────────────────────────────────────

from app.chat_places import (  # noqa: E402
    REFERENCE, SCHOOL_RADIUS_M, DongIndex, RuleClassifier, dong_answer, place_candidates, resolve_reference,
    school_answer, school_levels, source_list, today_kst,
)


@dataclass(frozen=True)
class Reply:
    intent: str
    answer: str | None
    sources: list[dict]
    result: dict | None = None
    clarify: str | None = None  # 확인 필요: district | ageGroup | householdType | conditions(생활 조건 미저장) | location(위치 이름 없음)
    no_source: bool = False  # 조건은 갖췄지만 질문 주제에 맞는 공공 자료 근거가 없다(혜택 근거 검색, 팀 합의 전 확장)
    classifier: str = "llm"  # 의도 분류 방식: llm | rule(AI 제공자가 없는 내부 시연의 낱말 규칙, 팀 합의 전 확장)
    guide: str | None = None  # 전용 화면 안내: neighborhoods | benefits(결과를 만들지 않고 화면 이동만 안내, 팀 합의 전 확장)

    def body(self, message_id: str | None = None) -> dict:
        """message_id: 피드백용 서명 답변 ID(app.feedback). 없으면 서명 없는 ID(피드백을 받지 않음)."""
        body = {
            "messageId": message_id or f"msg_{secrets.token_hex(12)}", "intent": self.intent, "noEvidence": self.answer is None,
            "answer": self.answer, "sources": self.sources if self.answer is not None else [], "result": self.result,
        }
        if self.clarify:
            body["clarify"] = self.clarify
        if self.no_source and self.answer is None:
            body["noEvidenceReason"] = "no_source"
        if self.classifier != "llm":
            body["classifier"] = self.classifier
        if self.guide:
            body["guide"] = self.guide
        return body


def no_evidence(intent: str, clarify: str | None = None) -> Reply:
    return Reply(intent, None, [], clarify=clarify)


# ── 전용 화면 안내(동네 추천·지원 혜택) ─────────────────────────
# 의도 분류가 동네·혜택으로 정한 탐색 질문은 상담에서 결과를 만들지 않고 전용 화면을 안내한다(정해진 문구, 추가 AI 호출 없음).
GUIDE_ANSWER = {
    "neighborhood": ("직장 위치, 주거 예산, 선호 시설에 맞는 동네를 찾고 계시군요! 동네 추천 서비스를 이용하시면 실제 전월세 실거래 자료와 "
                     "교통 정보를 기반으로 맞춤 동네를 추천받을 수 있어요. 생활 조건을 아직 저장하지 않았다면 먼저 입력하도록 안내해 드려요."),
    "benefit": ("받을 수 있는 공공서비스 혜택을 찾고 계시군요! 지원 혜택 서비스를 이용하시면 거주 지역, 연령대, 가구 형태에 맞는 "
                "지원 사업과 신청 방법을 확인할 수 있어요."),
}
_GUIDE_ROUTE = {"neighborhood": "neighborhoods", "benefit": "benefits"}
# 특정 혜택의 세부 사항을 묻는 질문(기존 조회·근거 답변 유지)
_BENEFIT_DETAIL = re.compile(r"신청|기한|마감|언제까지|서류|준비물|자격|얼마|금액|문의|연락처|전화")
# 대상 집단만 말한 탐색 질문의 낱말(구체적인 혜택 주제가 아니다)
_BENEFIT_GROUPS = frozenset(
    "청년 청년층 대학생 대학원생 학생 청소년 신혼부부 신혼 예비부부 부부 어르신 노인 장애인 임산부 임신부 다자녀 한부모 "
    "직장인 사회초년생 아동 저소득 전입자 내가 맞춤 공공서비스".split()
)


def guide_reply(intent: str) -> Reply:
    return Reply(intent, GUIDE_ANSWER[intent], [], guide=_GUIDE_ROUTE[intent])


def _benefit_explore(text: str) -> bool:
    """구·군·나이·세부 사항·구체적 주제 없이 받을 수 있는 혜택을 찾는 질문인지."""
    if analyze(text).districts or age_group_in(text) or _BENEFIT_DETAIL.search(text):
        return False
    return not (benefit_rag.topic_words(text) - _BENEFIT_GROUPS)


def benefit_guide(query: str, history: Sequence[HistoryTurn]) -> bool:
    """혜택 탐색 질문이고, 이전 대화에서 조회 조건(구·군·나이·가구)을 밝힌 적이 없을 때만 안내한다(기존 후속 질문 처리 유지)."""
    if not _benefit_explore(query):
        return False
    return not any(
        not _benefit_explore(t.query) and (analyze(t.query).districts or age_group_in(t.query) or household_in(t.query))
        for t in history
    )


class Stale(Exception):
    """근거 문서가 철회·변경됐다."""


def _choose(current, previous, saved, name: str):
    """현재 질문 > 확인된 이전 대화 > 저장한 생활 조건. 이전 대화와 저장 조건이 서로 다르면 정하지 않고 확인한다."""
    if current:
        return current, None
    if previous and saved and previous != saved:
        return None, name
    return previous or saved, None


@dataclass
class _Evidence:
    docs: list[ContextDoc]
    units: dict[str, tuple[Unit, dict, SearchHit]]  # 제시한 단위 ID → (단위, 현재 문서 행, 조각)
    versions: dict[str, str]  # 문서 ID → 확인한 버전
    legacy: str | None  # 버전 정보가 없는 이전 색인이면 그 색인의 문서 목록 해시


class ChatService:
    def __init__(
        self, settings: Settings, db: Database, vector_client: Callable[[], object | None], *, ai: AIService | None,
        embedder: Callable[[], E5Embedder] | None = None, clock: Callable[[], float] = time.monotonic, max_parallel: int = 4,
        places: Callable[[object], object] | None = None, map_service=None, rule_intents: bool = False,
    ):
        self._settings = settings
        # 동네 추천·비교·학교 조회 연결(FR-002). places(conn)는 동네 추천 화면과 같은 자료 묶음을 만든다.
        self._places = places
        self._map = map_service
        self._dong_index = DongIndex()
        # AI 제공자가 없을 때만 쓰는 낱말 규칙 분류(내부 시연, CHAT_RULE_INTENTS). AI가 있으면 쓰지 않는다.
        self._rules = RuleClassifier() if rule_intents and ai is None else None
        self._db = db
        self._vector_client = vector_client
        self._ai = ai
        self._load_embedder = embedder or (lambda: E5Embedder(settings.embedding_dir))
        self._embedder: E5Embedder | None = None
        self._store: VectorStore | None = None
        self._store_name: str | None = None
        self._lock = threading.Lock()
        # 상담 작업 스레드 한도. 시간 초과로 먼저 응답해도 끝나지 않은 작업은 자리를 계속 차지한다(스레드가 쌓이지 않음).
        self.pool = WorkPool(max_parallel, "chat")
        self._clock = clock
        self._benefit_store: VectorStore | None = None
        self._benefit_name: str | None = None

    @property
    def available(self) -> bool:
        return self._ai is not None or self._rules is not None

    def new_scope(self) -> CallScope:
        return CallScope(self._clock() + DEADLINE_S, clock=self._clock)

    def ask(
        self, query: str, history: Sequence[HistoryTurn], *, conditions: Callable[[], dict | None], scope: CallScope,
        guard: Callable[[], None] = lambda: None,
    ) -> Reply:
        """query와 history는 여기서 마스킹한다. 이후 단계(분류·임베딩·생성)는 마스킹한 값만 본다.
        guard: 외부 AI를 부르기 직전(재시도 포함)과 답하기 전에 부른다(생활 조건이 바뀌었으면 예외로 멈춘다)."""
        if self._ai is None and self._rules is None:
            raise ApiError(503, "AI_UNAVAILABLE", retryable=False)
        try:
            history = [HistoryTurn(clean_text(t.query), None if t.answer is None else clean_text(t.answer)) for t in history[-HISTORY_TURNS:]]
            reply = self._ask(clean_text(query), history, conditions, scope, guard)
            return reply if self._ai is not None else replace(reply, classifier="rule")
        except Cancelled as exc:
            raise AIError("cancelled" if exc.reason == "cancelled" else "timeout") from None

    @staticmethod
    def _check(scope: CallScope, guard: Callable[[], None]) -> None:
        scope.check()
        guard()

    def _ask(self, query: str, history: list[HistoryTurn], conditions, scope: CallScope, guard) -> Reply:
        regions = analyze(query)
        # 부산이 아닌 지역을 물으면 검색·조회·외부 AI 호출 없이 서비스 범위 밖으로 안내한다.
        if regions.outside:
            return no_evidence("other")
        past = [analyze(t.query) for t in history]
        # 이번 질문에 지역이 없고 이전 대화의 마지막 지역 언급이 부산 밖이었으면 그 맥락을 이어받는다(범위 밖).
        last_past = next((r for r in reversed(past) if r.mentioned), None)
        if not regions.mentioned and last_past is not None and last_past.outside:
            return no_evidence("other")
        self._check(scope, guard)
        # '거기 월세는 어때?'처럼 가리키는 말은 같은 대화의 마지막 행정동으로 바꾼다(서버가 만든 이전 답·질문에서만 찾는다).
        resolved = self._resolve_reference(query, history)
        if self._ai is None:
            intent, rewritten = self._rules.classify(resolved), resolved
            if intent == "settlement":
                raise ApiError(503, "AI_UNAVAILABLE", retryable=False)  # 인용 단위 선택은 AI가 필요하다(규칙으로 대신하지 않음)
        else:
            try:
                # 실제 첫 쓰기 직전에도 세션·대화·생활 조건을 확인한다(DNS·연결 대기 중 세션이 끝나면 보내지 않는다).
                intent, rewritten = self._ai.classify(query, history, scope.deadline, scope=scope, transmit=lambda: _guarded(guard))
            except AIError as exc:
                if exc.kind == "stale":
                    guard()  # 세션이 바뀌어 거부됐다: 알맞은 오류(401·409)로 바꾼다.
                    raise AIError("unavailable") from None
                raise
        self._check(scope, guard)
        # 이어지는 질문일 때만 다듬은 문장을 쓴다. LLM이 만든 문장도 다시 마스킹하고 길이를 제한한다.
        search = clean_text(rewritten)[:MAX_SEARCH_QUERY] if history else ""
        if search:
            rewritten_regions = analyze(search)
            # 질문·이전 질문·이전 답(서버가 만든 문장)에 나온 지역만 허용한다.
            allowed = (set(regions.districts) | {d for r in past for d in r.districts}
                       | {d for t in history if t.answer for d in analyze(t.answer).districts})
            # 질문·이전 대화에 없는 지역을 LLM이 만들었으면 다듬은 문장을 쓰지 않는다.
            if rewritten_regions.outside or not set(rewritten_regions.districts) <= allowed:
                search = ""
        previous = last_past.districts if last_past is not None and not regions.mentioned else []
        if regions.negated and not regions.districts:
            # 지역을 부정만 하고 대신할 곳을 말하지 않았다: 이전 대화·저장 조건으로 채우지 않고 묻는다.
            return no_evidence(intent if intent in ("settlement", "benefit") else "settlement", "district")
        previous = [d for d in previous if d not in regions.negated]
        if intent == "settlement":
            saved = None if regions.districts else conditions()
            saved_districts = [saved["district"]] if saved and saved.get("district") else []
            chosen, clarify = _choose(regions.districts, previous, saved_districts, "district")
            if clarify:
                return no_evidence("settlement", clarify)
            return self._settlement(query, search or query, history, chosen or None, scope, guard)
        if intent == "benefit":
            if benefit_guide(query, history):
                return guide_reply("benefit")
            return self._benefit(query, history, regions, previous, conditions, scope, guard)
        if intent == "neighborhood":
            return self._neighborhood(search or resolved, conditions, scope, guard)
        if intent == "school":
            return self._school(search or resolved, scope, guard)
        # 기타는 서비스 범위 밖이다. 가짜 결과를 만들지 않는다.
        return no_evidence(intent)

    # ── 동네·학교(FR-002 기능 연결) ──────────────────────────────
    def _resolve_reference(self, query: str, history: list[HistoryTurn]) -> str:
        if not history or not REFERENCE.search(query) or not self._db.configured:
            return query
        try:
            with self._db.connection() as conn:
                return clean_text(resolve_reference(query, history, self._dong_index.load(conn)))[:MAX_SEARCH_QUERY]
        except (ApiError, Cancelled):
            raise
        except Exception as exc:  # noqa: BLE001 - DB 장애·스키마 미적용: 바꾸지 않는다
            logger.warning("reference_resolve_failed type=%s", type(exc).__name__)
            return query

    def _neighborhood(self, text: str, conditions, scope: CallScope, guard) -> Reply:
        from app import neighborhoods as nb
        if self._places is None or not self._db.configured:
            return no_evidence("neighborhood")
        regions = analyze(text)
        self._check(scope, guard)
        try:
            with self._db.connection() as conn:
                named = self._dong_index.load(conn).find(text, regions.districts or None)
                if len({d.name for d in named}) < len(named) and not regions.districts:
                    return no_evidence("neighborhood", "district")  # 같은 이름의 행정동이 여러 구·군에 있다
                codes = list(dict.fromkeys(d.code for d in named))[:3]
                if not codes:
                    # 특정 동네가 없는 추천·탐색 질문: 상담에서 추천 결과를 만들지 않고 동네 추천 화면을 안내한다.
                    return guide_reply("neighborhood")
                result = nb.compare(codes, conditions(), self._places(conn))
                entries = []
                for rank, entry in enumerate(result["items"], 1):
                    entry["sources"] = source_list(conn, entry.pop("sourceIds"))
                    entries.append(entry | {"rank": rank, "reason": dong_answer(entry)})
                answer = "\n".join(e["reason"] for e in entries)
        except nb.RecommendUnavailable:
            return no_evidence("neighborhood")
        self._check(scope, guard)
        sources_all = list({s["url"]: s for e in entries for s in e["sources"]}.values())
        if not entries or not sources_all:
            return no_evidence("neighborhood")
        return Reply("neighborhood", answer, sources_all, {"neighborhoods": entries})

    def _school(self, text: str, scope: CallScope, guard) -> Reply:
        from app import school_search as ss
        if self._map is None or not self._db.configured:
            return no_evidence("school")
        self._check(scope, guard)
        today = today_kst()
        try:
            with self._db.connection() as conn:
                location = None
                named = self._dong_index.load(conn).find(text, analyze(text).districts or None)
                if len(named) == 1:
                    location = ss._dong(conn, named[0].label)
                for candidate in ([] if location else place_candidates(text)):
                    location = ss._station(conn, candidate) or ss._school(conn, candidate, today) or ss._dong(conn, candidate)
                    if location is not None:
                        break
                if location is None:
                    return no_evidence("school", "location")
                found = ss.search(conn, self._map, location.label, SCHOOL_RADIUS_M, today)
        except ss.SchoolDataUnavailable:
            return no_evidence("school")
        self._check(scope, guard)
        if not found.get("locationFound") or not found.get("sources"):
            return no_evidence("school", "location")
        levels = school_levels(text)
        schools = [s for s in found["schools"] if not levels or s["level"] in levels]
        return Reply("school", school_answer(found["location"]["label"], schools, levels), found["sources"], {"schools": schools})

    # ── 정착 상담 ────────────────────────────────────────
    def _settlement(self, query: str, search: str, history: list[HistoryTurn], districts: list[str] | None, scope: CallScope, guard) -> Reply:
        # 지역을 알 수 없으면 특정 구·군의 생활 정보로 답하지 않고 전국 공통 절차만 찾는다.
        hits, active = self._retrieve(search_text(search), districts, scope)
        scope.check()  # 검색이 오래 걸렸으면 근거 없음이 아니라 시간 초과다.
        if not hits:
            return no_evidence("settlement")
        evidence = self._evidence(hits, active)
        scope.check()
        if not evidence.docs:
            return no_evidence("settlement")
        ids = list(evidence.versions)

        def precheck() -> None:
            guard()
            self._confirm(ids, evidence, active)

        try:
            precheck()
            try:
                draft = self._ai.answer(
                    query, history, evidence.docs, scope.deadline, standalone=search, scope=scope, precheck=precheck,
                    transmit=lambda: self._transmit(ids, evidence, active, guard),
                )
            except AIError as exc:
                if exc.kind != "stale":
                    raise
                guard()  # 세션 문제면 그 오류, 아니면 근거 문서가 바뀐 것이다.
                raise Stale() from None
            self._check(scope, guard)
            if not draft.answerable or not draft.units:
                return no_evidence("settlement")
            chosen = []
            for unit_id in draft.units:
                if unit_id not in evidence.units:
                    logger.warning("chat_rejected reason=unknown_unit")
                    return no_evidence("settlement")
                chosen.append(evidence.units[unit_id])
            # 서로 다른 구·군 문서의 단위를 섞지 않는다(충돌할 수 있는 근거).
            if len({row["district"] for _, row, _ in chosen if row["district"]}) > 1:
                logger.warning("chat_rejected reason=mixed_regions")
                return no_evidence("settlement")
            chosen = [c for c in chosen if relevant(search, c[0], c[1]["title"])]
            if not chosen:
                logger.warning("chat_rejected reason=irrelevant")
                return no_evidence("settlement")
            # 답을 돌려주기 직전에 문서가 그대로인지 다시 확인한다.
            self._confirm(ids, evidence, active)
        except Stale:
            logger.warning("chat_rejected reason=stale_document")
            return no_evidence("settlement")
        lines = [f"- {mask_sensitive(unit.display())} ({row['district'] or NATIONWIDE} · {row['title']})" for unit, row, _ in chosen]
        return Reply("settlement", ANSWER_HEADER + "\n" + "\n".join(lines), _sources([row for _, row, _ in chosen]))

    def _retrieve(self, search: str, districts: list[str] | None, scope: CallScope) -> tuple[list[SearchHit], dict | None]:
        try:
            store, embedder, active = self._open()
            scope.check()
            # 철회·변경된 문서를 걸러 낼 몫까지 넉넉히 찾는다.
            top_k = self._settings.rag_top_k
            retriever = RAGRetriever(store, embedder, top_k=min(20, top_k * 3), min_score=self._settings.rag_min_score)
            if districts is None:
                hits = [h for h in retriever.retrieve(search, districts=[NATIONWIDE_ONLY]).hits if h.region == NATIONWIDE]
            else:
                hits = retriever.retrieve(search, districts=districts).hits
            return hits, active
        except TextTooLong:
            return [], None
        except (EmbeddingUnavailable, VectorStoreUnavailable, VectorStoreIncompatible) as exc:
            logger.error("chat_search_failed type=%s", type(exc).__name__)
            raise ApiError(503, "SERVICE_UNAVAILABLE") from None
        except (ApiError, Cancelled):
            raise
        except Exception as exc:  # noqa: BLE001 - ChromaDB 연결 오류 종류가 다양하다.
            logger.error("chat_search_failed type=%s", type(exc).__name__)
            raise ApiError(503, "SERVICE_UNAVAILABLE") from None

    def _evidence(self, hits: list[SearchHit], active: dict) -> _Evidence:
        """검색 결과를 현재 문서 버전과 맞추고, 조각이 담은 인용 단위를 만든다(문서별로 묶어 번호를 붙인다)."""
        legacy = self._legacy_digest(active)
        with self._db.connection() as conn:
            rows = DocumentRepository(conn).current(sorted({h.document_id for h in hits}), body=True)
        manifest = (active.get("settings") or {}).get("manifest") or {}
        grouped: dict[str, list[SearchHit]] = {}
        quarantine = {i: (quarantined_text(r["body"]), allowed_lines(r["body"])) for i, r in rows.items()}
        for hit in hits:
            row = rows.get(hit.document_id)
            if row is None or not usable(hit.document_id, row.get("content_sha256"), url=row.get("url"), license=row.get("license")):
                continue  # 철회된 문서, 권리 확인 보류 문서
            if touches_quarantine(hit.text, *quarantine[hit.document_id]):
                continue  # 이전 색인에 남은 권리 미확인 본문(일부라도)이 든 조각(검색 결과로도 쓰지 않는다)
            version = document_version(row)
            if legacy is None and (hit.doc_version != version or (manifest.get(hit.document_id) or {}).get("version") != version):
                continue  # 색인 뒤 바뀐 문서
            if hit.document_id not in grouped and len(grouped) >= self._settings.rag_top_k:
                continue
            grouped.setdefault(hit.document_id, []).append(hit)
        docs: list[ContextDoc] = []
        units: dict[str, tuple[Unit, dict, SearchHit]] = {}
        versions: dict[str, str] = {}
        number = 0
        for document_id, doc_hits in grouped.items():
            row = rows[document_id]
            body = service_body(row["body"])  # 권리 미확인 부분을 뺀 본문으로만 인용 단위와 주변 문맥을 만든다
            all_units = build_units(body)
            seen, offered = set(), []
            for hit in doc_hits:
                for unit in covered_by(all_units, body, hit.text):
                    if unit.citable and unit.key not in seen:
                        seen.add(unit.key)
                        offered.append((unit, hit))
            if not offered:
                continue
            number += 1
            context_units = []
            for k, (unit, hit) in enumerate(offered, start=1):
                unit_id = f"{number}-{k}"
                masked = Unit(unit.key, _mask(unit.section), _mask(unit.context), mask_sensitive(unit.text), unit.lines, True)
                units[unit_id] = (masked, row, hit)
                context_units.append(ContextUnit(unit_id, masked.section, masked.context, masked.text))
            base_date = row["base_date"].isoformat() if row["base_date"] else None
            docs.append(ContextDoc(number, row["district"] or NATIONWIDE, row["title"], base_date, tuple(context_units)))
            versions[document_id] = document_version(row)
        return _Evidence(docs, units, versions, legacy)

    def _legacy_digest(self, active: dict) -> str | None:
        """버전 정보가 없는 이전 색인이면, 지금 제공 중인 문서 전체가 그 색인을 만들 때와 같아야만 쓴다(하나라도 바뀌거나 철회되면 색인 전체를 쓰지 않음)."""
        settings = active.get("settings") or {}
        if settings.get("manifest"):
            return None
        with self._db.connection() as conn:
            current = DocumentRepository(conn).all_current()
        digest = legacy_content_hash(current, {k: v for k, v in settings.items() if k != "manifest"})
        if digest != active["content_sha256"]:
            logger.error("chat_index_stale collection=%s", active["collection"])
            raise ApiError(503, "SERVICE_UNAVAILABLE")
        return digest

    @contextmanager
    def _transmit(self, ids: list[str], evidence: _Evidence, active: dict, guard: Callable[[], None]) -> Iterator[None]:
        """생성 요청의 실제 첫 쓰기 동안 근거 문서 행을 잠근 채(FOR SHARE) 철회·변경이 없는지 확인한다.
        철회·갱신은 이 쓰기가 끝날 때까지 기다리므로, 확인한 뒤 바뀐 문서가 처음 보내지는 일이 없다."""
        guard()
        with self._db.connection() as conn, conn.transaction():
            repo = DocumentRepository(conn)
            rows = repo.current(ids, lock=True)
            current = repo.all_current(lock=True) if evidence.legacy is not None else None
            if set(rows) != set(ids) or any(document_version(rows[i]) != evidence.versions[i] for i in ids):
                raise Stale()
            if evidence.legacy is not None:
                settings = {k: v for k, v in (active.get("settings") or {}).items() if k != "manifest"}
                if legacy_content_hash(current, settings) != evidence.legacy:
                    raise Stale()
            yield

    def _confirm(self, ids: list[str], evidence: _Evidence, active: dict) -> None:
        """근거 문서가 지금도 철회되지 않았고 같은 버전인지. 아니면 Stale."""
        with self._db.connection() as conn:
            rows = DocumentRepository(conn).current(ids)
            current = DocumentRepository(conn).all_current() if evidence.legacy else None
        if set(rows) != set(ids) or any(document_version(rows[i]) != evidence.versions[i] for i in ids):
            raise Stale()
        if evidence.legacy is not None:
            settings = {k: v for k, v in (active.get("settings") or {}).items() if k != "manifest"}
            if legacy_content_hash(current, settings) != evidence.legacy:
                raise Stale()

    def _open(self) -> tuple[VectorStore, E5Embedder, dict]:
        with self._db.connection() as conn:
            active = VectorIndexRepository(conn).active()
        client = self._vector_client()
        # 완성돼 활성화된 색인이 없으면 자료가 없다고 답하지 않고 이용 불가로 알린다.
        if active is None or client is None or active["embedding_model"] != MODEL_ID:
            raise ApiError(503, "SERVICE_UNAVAILABLE")
        with self._lock:
            if self._embedder is None:
                self._embedder = self._load_embedder()
            if self._store is None or self._store_name != active["collection"]:
                self._store = VectorStore(client, active["collection"], embedding_model=MODEL_ID, create=False)
                self._store_name = active["collection"]
            return self._store, self._embedder, active

    # ── 혜택(정형 조회). AI가 혜택을 설명하지 않는다: 혜택 원문은 아직 벡터 색인 전이다(AI-REQ-01) ──
    def _benefit(self, query: str, history: list[HistoryTurn], regions, previous: list[str], conditions, scope: CallScope, guard) -> Reply:
        saved = conditions() or {}
        named = regions.districts
        if len(named) > 1 or (not named and len(previous) > 1):
            return no_evidence("benefit", "district")
        district, clarify = _choose(named[0] if named else None, previous[0] if previous else None, saved.get("district"), "district")
        if clarify:
            return no_evidence("benefit", clarify)
        past_age = next((a for a in (age_group_in(t.query) for t in reversed(history)) if a), None)
        past_home = next((h for h in (household_in(t.query) for t in reversed(history)) if h), None)
        age, clarify = _choose(age_group_in(query), past_age, saved.get("ageGroup"), "ageGroup")
        if clarify:
            return no_evidence("benefit", clarify)
        household, clarify = _choose(household_in(query), past_home, saved.get("householdType"), "householdType")
        if clarify:
            return no_evidence("benefit", clarify)
        if not (district and age and household):
            return no_evidence("benefit")
        self._check(scope, guard)
        with self._db.connection() as conn:
            sources = DataSourceRepository(conn)
            if not sources.is_collected(BENEFIT_SOURCE):
                raise ApiError(503, "SERVICE_UNAVAILABLE")
            found = list_for(BenefitRepository(conn), district, age, household)
            source = next(s for s in sources.list() if s["id"] == BENEFIT_SOURCE)
        self._check(scope, guard)
        if not found.items:
            return no_evidence("benefit")
        scope_text = "부산시 전체 대상 혜택 후보" if found.isCityWideFallback else f"{district}와 부산시 혜택 후보"
        if benefit_rag.topic_words(query):
            # 주제가 있는 질문(예: '청년 월세 지원')은 혜택 원문 근거를 찾는다. 근거 색인을 쓸 수 없으면 기존 정형 목록으로 답한다.
            grounded = self._benefit_evidence(query, district, found, scope_text, scope, guard)
            if grounded is not None:
                return grounded
        answer = (
            f"{district}, {_AGE_LABEL[age]}, {_HOUSEHOLD_LABEL[household]} 조건으로 조회한 {scope_text}가 {len(found.items)}건 있어요. "
            "지원 혜택 화면에서 같은 조건으로 목록과 공식 원문을 확인할 수 있어요. 지원 대상과 신청 가능 여부는 해당 기관에서 최종 확인해 주세요."
        )
        return Reply("benefit", answer, [{
            "title": source["name"], "provider": f"{source['agency']}(공공데이터포털)", "url": source["url"],
            "baseDate": source["base_date"].isoformat() if source["base_date"] else None,
        }], found.model_dump(mode="json"))


    def _open_benefit_index(self):
        """혜택 전용 컬렉션(정착 상담 색인과 별개). 설정이 없거나 운영 환경이거나 열 수 없으면 None."""
        name = self._settings.benefit_collection
        if not name or self._settings.app_env == "production":
            return None
        client = self._vector_client()
        if client is None:
            return None
        try:
            with self._lock:
                if self._embedder is None:
                    self._embedder = self._load_embedder()
                if self._benefit_store is None or self._benefit_name != name:
                    self._benefit_store = benefit_rag.open_store(client, name)
                    self._benefit_name = name
                return self._benefit_store, self._embedder
        except (benefit_rag.BenefitIndexUnavailable, EmbeddingUnavailable) as exc:
            logger.warning("benefit_index_unavailable type=%s", type(exc).__name__)
            return None

    def _benefit_evidence(self, query: str, district: str, found, scope_text: str, scope: CallScope, guard) -> Reply | None:
        """정형 조건 후보 중 질문과 관련된 근거가 있는 혜택만, DB 원문 값으로 답한다. 근거가 없으면 근거 없음(no_source)."""
        opened = self._open_benefit_index()
        if opened is None:
            return None
        store, embedder = opened
        allowed = {item.id for item in found.items}
        try:
            with self._db.connection() as conn:
                evidence = benefit_rag.search(
                    conn, store, embedder, search_text(query), district, min_score=self._settings.benefit_min_score, allowed=allowed,
                )
        except TextTooLong:
            evidence = []
        except (ApiError, Cancelled):
            raise
        except Exception as exc:  # noqa: BLE001 - ChromaDB·임베딩 오류 종류가 다양하다. 기존 정형 목록으로 답한다.
            logger.error("benefit_search_failed type=%s", type(exc).__name__)
            return None
        self._check(scope, guard)
        if not evidence:
            return Reply("benefit", None, [], no_source=True)
        by_id = {item.id: item for item in found.items}
        items = [by_id[e.benefit_id].model_dump(mode="json") for e in evidence]
        sources = benefit_rag.sources_for(evidence)
        if not benefit_rag.consistent(items, evidence, sources):
            logger.error("benefit_evidence_rejected reason=id_mismatch")
            return Reply("benefit", None, [], no_source=True)
        from app.routes.benefits import _today
        answer = benefit_rag.compose(evidence, _today(), scope_text)
        result = {"items": items, "isCityWideFallback": all(i["level"] == "city" for i in items)}
        return Reply("benefit", answer, sources, result)


_AGE_LABEL = dict(zip(AGE_GROUPS, ("19세 미만", "19~34세", "35~49세", "50~64세", "65세 이상")))
_HOUSEHOLD_LABEL = {"single": "1인 가구", "couple": "부부·커플", "with-children": "자녀 동반", "other": "기타 가구"}


@contextmanager
def _guarded(guard: Callable[[], None]) -> Iterator[None]:
    guard()
    yield


def _mask(text: str | None) -> str | None:
    return None if text is None else mask_sensitive(text)


def _sources(rows: Sequence[dict]) -> list[dict]:
    """출처는 확인한 문서 버전의 저장값으로만 만든다(LLM이 쓴 주소를 쓰지 않음). 같은 문서는 한 번만 보여 준다."""
    out: dict[str, dict] = {}
    for row in rows:
        out.setdefault(row["id"], {
            "title": row["title"], "provider": f"{row['provider']} · {row['license']}", "url": row["url"],
            "baseDate": row["base_date"].isoformat() if row["base_date"] else None,
        })
    return list(out.values())


def api_error(exc: AIError) -> ApiError:
    if exc.kind == "timeout":
        return ApiError(504, "TIMEOUT", retryable=True)
    if exc.kind == "cancelled":
        return ApiError(401, "SESSION_EXPIRED")
    headers = {"Retry-After": str(max(1, int(exc.retry_after + 0.999)))} if exc.kind == "rate_limited" and exc.retry_after else None
    return ApiError(503, "AI_UNAVAILABLE", retryable=exc.kind not in ("auth", "blocked"), headers=headers)
