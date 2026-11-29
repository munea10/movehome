"""상담의 동네·학교 기능 연결(FR-002·005·007·009·015, COMP-03 ChatOrchestrator 보조).

- 동네: 질문(또는 이전 대화로 채운 질문)에 행정동 이름이 있으면 그 동네의 전월세 평균·최근접 역(비교 기능과 같은 자료),
  없으면 세션에 저장한 생활 조건으로 추천 3곳(동네 추천 기능과 같은 계산). 답 문장은 계산 값으로만 만든다(LLM이 만들지 않음).
- 학교: 질문의 역·행정동·학교 이름(검증된 좌표)으로 반경 2km 학교 목록(학교 조회 기능과 같은 계산).
- 후속 질문(FR-005): '거기·그 동네' 같은 말은 같은 대화의 직전 답(서버가 만든 문장)·질문에 나온 마지막 행정동으로 바꾼다.
- 규칙 분류(RuleClassifier): AI 제공자가 없는 내부 시연에서만 쓰는 낱말 규칙 분류다(CHAT_RULE_INTENTS, 기본 꺼짐).
  LLM 의도 분류(AI-REQ-05)를 대신하는 평가 대상이 아니며, 정착 상담(인용 단위 선택)은 이 경우에도 AI가 필요하다.
"""
import re
import threading
from dataclasses import dataclass
from datetime import date

from app.ai import HistoryTurn

REFERENCE = re.compile(r"(거기|그곳|그쪽|그\s*동네|그\s*동|그\s*지역|그\s*근처|저기)")
_JE = re.compile(r"제(?=\d)")
SCHOOL_RADIUS_M = 2000


def _key(name: str) -> str:
    return _JE.sub("", name.replace(" ", ""))


@dataclass(frozen=True)
class DongName:
    code: str
    name: str
    district: str

    @property
    def label(self) -> str:
        return f"{self.district} {self.name}"


class DongIndex:
    """좌표가 있는 행정동 이름(공식 표기와 '제' 없는 표기 모두). DB 내용이 바뀌면 다시 읽도록 count로 확인한다."""

    def __init__(self):
        self._lock = threading.Lock()
        self._names: list[DongName] = []
        self._count = -1

    def load(self, conn) -> "DongIndex":
        count = conn.execute("SELECT count(*) AS n FROM admin_dongs WHERE lat IS NOT NULL").fetchone()["n"]
        with self._lock:
            if count != self._count:
                rows = conn.execute("""SELECT a.code, a.name, d.name AS district FROM admin_dongs a JOIN districts d ON d.code = a.district_code
                                       WHERE a.lat IS NOT NULL ORDER BY a.code""").fetchall()
                self._names = [DongName(r["code"], r["name"], r["district"]) for r in rows]
                self._count = count
        return self

    def find(self, text: str, districts: list[str] | None = None) -> list[DongName]:
        """글에 나온 행정동. 긴 이름을 먼저 보고(예: '우제1동' 안의 '우동' 오인 방지), 구·군이 함께 나오면 그 구·군만."""
        squashed = _key(text)
        found: list[DongName] = []
        taken: list[tuple[int, int]] = []
        for dong in sorted(self._names, key=lambda d: -len(_key(d.name))):
            key = _key(dong.name)
            start = squashed.find(key)
            while start >= 0:
                end = start + len(key)
                if not any(s < end and start < e for s, e in taken):
                    found.append(dong)
                    taken.append((start, end))
                    break
                start = squashed.find(key, start + 1)
        if districts:
            found = [d for d in found if d.district in districts] or found
        return found

    def last_in(self, history: list[HistoryTurn]) -> DongName | None:
        """같은 대화의 마지막 행정동(최근 답 → 그 질문 순서). 답에 여러 곳이면 처음 나온 곳(추천 1위)."""
        for turn in reversed(history):
            for text in (turn.answer, turn.query):
                if not text:
                    continue
                found = self.find(text)
                if found:
                    squashed = _key(text)
                    return min(found, key=lambda d: squashed.find(_key(d.name)))
        return None


def resolve_reference(query: str, history: list[HistoryTurn], index: DongIndex) -> str:
    """'거기 월세는 어때?' → '부산진구 범천제1동 월세는 어때?'. 이미 행정동이 있거나 가리킬 곳이 없으면 그대로."""
    if not REFERENCE.search(query) or index.find(query):
        return query
    last = index.last_in(history)
    return REFERENCE.sub(last.label, query, count=1) if last else query


# ── 답 문장(계산 값만) ─────────────────────────────────────────

def dong_answer(entry: dict) -> str:
    parts = [f"{entry['district']} {entry['name']} 정보예요."]
    rent = entry.get("rent")
    if rent and rent.get("avgDeposit") is not None and rent.get("monthlySamples"):
        parts.append(f"아파트 월세 실거래 평균은 보증금 {rent['avgDeposit']:,}만원·월세 {rent['avgMonthly']:,}만원이에요(표본 {rent['monthlySamples']}건, {rent['period']}).")
    if rent and rent.get("jeonseAvgDeposit") is not None and rent.get("jeonseSamples"):
        parts.append(f"아파트 전세 실거래 평균은 {rent['jeonseAvgDeposit']:,}만원이에요(표본 {rent['jeonseSamples']}건).")
    if not rent:
        parts.append("이 동네의 전월세 실거래 통계는 확인되지 않았어요.")
    station = entry.get("station")
    if station:
        parts.append(f"가장 가까운 도시철도역은 {station['name']}({station['line']})으로 직선 {station['distanceM']:,}m예요.")
    parts.append("실거래 평균은 참고값이며 실제 매물 가격과 다를 수 있어요.")
    return " ".join(parts)


def recommend_answer(neighborhoods: list[dict], notes: list[str]) -> str:
    lines = ["저장한 생활 조건으로 계산한 추천 동네 3곳이에요."]
    lines += [f"{n['rank']}. {n['district']} {n['name']}: {n['reason']}" for n in neighborhoods]
    lines += notes
    lines.append("동네 추천 화면에서 지도와 비교 표로 확인할 수 있어요.")
    return "\n".join(lines)


_LEVEL_WORDS = (("elementary", ("초등",)), ("middle", ("중학",)), ("high", ("고등", "고교")))
_LEVEL_LABEL = {"elementary": "초등학교", "middle": "중학교", "high": "고등학교", "special": "특수학교", "other": "기타"}
_SCHOOL_NOISE = re.compile(r"(초\s*중\s*고|초등학교|중학교|고등학교|초등|중학|고등|학교|고교|근처|주변|인근|가까운|가까이|에서|에|의|은|는|이|가|있는|있어요|있나요|"
                           r"있어|알려\s*줘|알려\s*주세요|어디|목록|정보|좀|무슨|어떤|뭐|요|\?|!|\.)")


def school_levels(text: str) -> set[str]:
    return {level for level, words in _LEVEL_WORDS if any(w in text for w in words)}


def place_candidates(text: str) -> list[str]:
    """질문에서 위치 이름 후보(긴 것부터). 역·행정동·학교 이름 찾기(검증된 좌표)에만 쓴다."""
    tokens = [t for t in _SCHOOL_NOISE.sub(" ", text).split() if t]
    out = []
    for size in (2, 1):
        for i in range(len(tokens) - size + 1):
            out.append(" ".join(tokens[i:i + size]))
    return list(dict.fromkeys(out))


def school_answer(label: str, schools: list[dict], levels: set[str]) -> str:
    counts = {k: sum(1 for s in schools if s["level"] == k) for k in ("elementary", "middle", "high")}
    head = f"{label} 반경 2km 안 학교 {len(schools)}곳이에요(초 {counts['elementary']}·중 {counts['middle']}·고 {counts['high']})."
    if levels:
        head = f"{label} 반경 2km 안 {'·'.join(_LEVEL_LABEL[x] for x in sorted(levels))} {len(schools)}곳이에요."
    nearest = [f"{s['name']}({_LEVEL_LABEL.get(s['level'], '')}, 직선 {s['distanceM']:,}m)" for s in schools[:5] if s.get("distanceM") is not None]
    body = f" 가까운 곳: {', '.join(nearest)}." if nearest else ""
    return head + body + " 실제 배정 학교는 관할 교육지원청에서 확인해야 해요. 학교 정보 화면에서 지도로 볼 수 있어요."


# ── 규칙 분류(내부 시연 전용) ──────────────────────────────────

_RULES = (
    ("settlement", re.compile(r"(전입|전학\s*절차|확정일자|임대차|신고|쓰레기|분리배출|배출|폐기물|재활용|주차|민원|여권|지방세|세금|등본|주소\s*이전|무인발급)")),
    ("school", re.compile(r"(초등학교|중학교|고등학교|초중고|학교)")),
    ("benefit", re.compile(r"(지원금|혜택|수당|바우처|지원\s*사업|보조금|장려금|축하금|지원\s*받|받을\s*수\s*있는|복비|이사비|지원\s*있)")),
    ("neighborhood", re.compile(r"(동네|추천|살기|어디\s*살|이사\s*갈|월세|전세|시세|집값|실거래|비교|역세권|출퇴근)")),
)


class RuleClassifier:
    """낱말 규칙 분류. 위에서부터 처음 맞는 규칙을 쓴다(정착 절차 낱말 우선: '전학 절차'는 학교 조회가 아니다)."""

    def classify(self, query: str) -> str:
        return next((intent for intent, pattern in _RULES if pattern.search(query)), "other")


def source_list(conn, ids: list[str]) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, agency, url, base_date FROM data_sources WHERE id = ANY(%s) AND url IS NOT NULL ORDER BY id", (ids,)
    ).fetchall()
    return [{"title": r["name"], "provider": r["agency"], "url": r["url"],
             "baseDate": r["base_date"].isoformat() if r["base_date"] else None} for r in rows]


def today_kst() -> date:
    from datetime import datetime

    from app.map_service import KST
    return datetime.now(KST).date()
