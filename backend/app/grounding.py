"""인용 단위(AI-REQ-01·06, H1).

LLM이 원문 문자열이나 그 경계를 고르지 않는다. 서버가 저장된 문서 본문(한 문서 버전)에서 인용 단위를 만들고 ID를 붙이며,
LLM은 질문에 맞는 단위 ID만 고른다. 답변은 서버가 그 단위의 원문으로 만든다(LLM이 쓴 문장·주소는 답변에 들어갈 수 없다).

인용 단위
- 기본은 정제된 본문의 한 줄(문장·목록 한 줄·표 한 행). 줄을 마침표로 자르지 않으므로 소수점(1.5만원)·날짜·조문 번호·약어에서
  끊기지 않고, 괄호 속 조건이 같은 줄에 있으면 함께 남는다. 600자를 넘는 줄만 괄호 밖의 '…다. / …요.' 뒤에서 나눈다.
- 바로 다음 줄(문장)이 '단,·다만·단서·※'로 시작하는 예외·조건이면 앞 단위에 붙인다(예외만 따로 고를 수 없다).
- '…다음과 같습니다'·'…:'로 끝나는 안내 뒤의 목록은 그 안내를 앞에 붙인다(목록 한 줄만으로는 대상이 빠진다).
- 단위마다 가장 가까운 제목을 문맥으로 붙인다.
- 표 한 행은 표 제목과 '(단위: …)' 줄을 함께 붙인다. 숫자만 있는 칸이 있는데 단위를 칸 이름·행·표 제목·단위 줄 어디에서도
  찾을 수 없으면 그 행은 인용할 수 없다(citable=False).
- 법제처 외 기관의 보도자료·안내를 옮긴 부분('<출처: 국토교통부 …>' 상자, '[… 보도자료 …]' 참조 줄)은 이용 조건을 확인하지 못해 인용하지 않는다.
한계: 단위가 진짜 원문이어도 질문과 무관할 수 있다. 서버는 질문의 핵심어가 단위·문서명·제목에 하나도 없으면 쓰지 않지만,
의미가 맞는지는 최종 평가·사람 검토로 확인해야 한다.
"""
import re
from dataclasses import dataclass

UNIT_VERSION = 1
MAX_LINE = 600
_ROW = re.compile(r"^[^|]{1,40}:\s.*\|")  # '머리글: 값 | 머리글: 값'
_UNIT_LINE = re.compile(r"^\(?\s*단\s*위\s*[:：]")
_CONTINUATION = re.compile(r"^(?:[-ㆍ·•※*]\s*)?(?:단[,，\s]|다만|단서|\(단(?!\s*위)|※\s*단(?!\s*위)|그러나\s)")  # '(단위: …)'는 예외가 아니다
_INTRO = re.compile(r"(?:[:：]|다음과\s*같(?:습니다|다|아요)\.?|아래와\s*같(?:습니다|다|아요)\.?)$")
_LIST = re.compile(r"^(?:[-ㆍ·•√※◇☞○□▸▹]|\d{1,2}[.)]\s|[가-하][.)]\s|[①-⑳])")
_NUMERIC = re.compile(r"^(?=.*\d)[\d,.\s~∼\-]+$")
# 숫자만 있으면 단위가 꼭 필요한 칸(금액·양). 개수·번호·등급(종수·면수·연번·급지 등)은 단위 없이도 뜻이 같다.
_MEASURE_KEY = re.compile(r"수수료|요금|금액|가격|비용|단가|처리비|보증금|월세|임대료|세액|과태료|벌금|수당|지원금|용량|무게|중량|면적|크기|길이|거리|높이|폭")
_UNIT_WORD = re.compile(r"(원|천원|만원|억|ℓ|리터|kg|㎏|g|㎡|m|cm|㎝|%|개|매|장|대|건|명|회|일|시간|분|개월|년|부|통|권)")
_HAS_UNIT_IN_TITLE = re.compile(r"\(\s*(?:단위\s*[:：]?\s*)?[^)]*(원|천원|만원|ℓ|kg|㎏|㎡|%)[^)]*\)|단\s*위")
_SENTENCE_END = re.compile(r"(?<=[다요]\.)\s+|(?<=[?!])\s+")


@dataclass(frozen=True)
class Unit:
    key: str  # 같은 문서 버전에서 안정적인 ID(본문 줄 번호 기반)
    section: str | None  # 가장 가까운 제목
    context: str | None  # 표 제목·단위 줄·목록 안내 등 붙인 문맥
    text: str  # 원문(줄 또는 줄 일부, 예외 줄 포함)
    lines: tuple[int, ...]  # 덮는 본문 줄 번호
    citable: bool
    reason: str | None = None

    def display(self) -> str:
        """답변에 보이는 문구: [제목] 문맥 원문"""
        head = f"[{self.section}] " if self.section and self.section not in self.text else ""
        context = f"{self.context} " if self.context else ""
        return f"{head}{context}{self.text}"


def _split_sentences(line: str) -> list[str]:
    """괄호 밖의 '…다.'·'…요.'·'?'·'!' 뒤에서만 나눈다."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(line):
        if ch in "([{「『〈《":
            depth += 1
        elif ch in ")]}」』〉》" and depth:
            depth -= 1
        elif depth == 0 and ch == " " and _SENTENCE_END.match(line, i) and i > start:
            if line[max(0, i - 2):i] in ("다.", "요.") or line[i - 1] in "?!":
                out.append(line[start:i].strip())
                start = i + 1
    out.append(line[start:].strip())
    return [p for p in out if p]


def _row_needs_unit(row: str) -> bool:
    """숫자만 있는 칸이 있고 그 칸 이름에 단위가 없으면 True"""
    for cell in row.split("|"):
        key, sep, value = cell.partition(":")
        if not sep:
            continue
        if _NUMERIC.fullmatch(value.strip() or "x") and _MEASURE_KEY.search(key) and not _HAS_UNIT_IN_TITLE.search(key):
            return True
    return False


_SOURCE_LINE = re.compile(r"^<\s*출처\s*[:：]")
_THIRD_PARTY_REF = re.compile(r"\[[^\]]*(?:보도자료|자주하는\s*질문|FAQ)[^\]]*\]")


def third_party_lines(raw: list[str]) -> set[int]:
    """이용 조건을 확인하지 못한 제3자 자료(법제처 외 기관의 보도자료·안내를 옮긴 부분)의 줄.
    '<출처: …>'로 끝나는 상자는 바로 앞의 '[…]' 상자 제목(없으면 가장 가까운 제목)까지, '[… 보도자료 …]' 참조가 붙은 줄은 그 줄."""
    out: set[int] = set()
    for i, line in enumerate(raw):
        if _SOURCE_LINE.match(line) and "법제처" not in line:
            j = i
            while j > 0 and not raw[j - 1].startswith("## "):
                j -= 1
                if raw[j].startswith("["):
                    break
            out.update(range(j, i + 1))
        elif _THIRD_PARTY_REF.search(line):
            out.add(i)
    return out


MAX_CONTEXT = 1500  # 예외·조건을 모두 붙인 단위의 상한. 넘으면 경계를 정할 수 없어 인용하지 않는다.
_UNIT_NAMES = re.compile(r"천원|만원|원|ℓ|리터|kg|㎏|㎡|cm|㎝|m|%|개|매|장|대|건|명|회|일|시간|분|개월|년")


def _unit_count(unit_line: str) -> int:
    """단위 줄에 적힌 서로 다른 단위의 수('(단위:천원)' → 1, '(단위: 원, kg)' → 2)"""
    return len(set(_UNIT_NAMES.findall(unit_line.split(":", 1)[-1].split("：", 1)[-1])))


def _measure_cells(row: str) -> int:
    """단위가 필요한데 칸 이름에 단위가 없는 숫자 칸의 수"""
    count = 0
    for cell in row.split("|"):
        key, sep, value = cell.partition(":")
        if sep and _NUMERIC.fullmatch(value.strip() or "x") and _MEASURE_KEY.search(key) and not _HAS_UNIT_IN_TITLE.search(key):
            count += 1
    return count


def _ends_intro(text: str) -> bool:
    return bool(re.search(r"(?:[:：]|다음과\s*같(?:습니다|다|아요)\.?|아래와\s*같(?:습니다|다|아요)\.?|경우(?:에는|에)?\s*[:：]?|다음\s*경우[^.]*)$", text.strip()))


def build_units(body: str) -> list[Unit]:
    """표(빈 줄·제목·표가 아닌 줄로 나뉜 연속 행 묶음)마다 그 표 바로 앞의 단위 줄만 쓴다(다음 표로 물려주지 않음).
    예외·조건은 줄 수 제한 없이 이어진 것을 모두 붙이고, 예외 안내('단, 다음의 경우:') 뒤 목록도 함께 붙인다."""
    raw = [line.strip() for line in body.split("\n")]
    foreign = third_party_lines(raw)
    units: list[Unit] = []
    section: str | None = None
    pending_unit: str | None = None  # 다음 표에 쓸 단위 줄(표가 시작되기 전)
    table_unit: str | None = None  # 지금 표의 단위 줄
    in_table = False
    intro: str | None = None
    consumed: set[int] = set()
    for i, line in enumerate(raw):
        if i in consumed:
            continue
        if not line:
            # 빈 줄은 표·목록의 경계다.
            in_table, table_unit, pending_unit, intro = False, None, None, None
            continue
        if line.startswith("## ") or line.startswith("# "):
            section, pending_unit, table_unit, in_table, intro = line.lstrip("#").strip(), None, None, False, None
            continue
        if _UNIT_LINE.match(line) or (not _ROW.match(line) and "단위" in line and "|" in line):
            pending_unit, in_table = line, False
            continue
        is_row = bool(_ROW.match(line))
        if is_row and not in_table:
            in_table, table_unit, pending_unit = True, pending_unit, None  # 새 표: 바로 앞 단위 줄만 물려받는다
        elif not is_row and in_table:
            in_table, table_unit = False, None
        text, covered = line, [i]
        j = i + 1
        attach_list = _ends_intro(text) and bool(_CONTINUATION.match(line))
        while j < len(raw) and raw[j] and not raw[j].startswith("## "):
            nxt = raw[j]
            if _CONTINUATION.match(nxt):
                attach_list = _ends_intro(nxt)
            elif not (attach_list and _LIST.match(nxt)):
                break
            text += " " + nxt
            covered.append(j)
            consumed.add(j)
            j += 1
        blocked = "third-party" if foreign & set(covered) else "context-too-long" if len(text) > MAX_CONTEXT else None
        if is_row:
            title_has_unit = bool(section and _HAS_UNIT_IN_TITLE.search(section))
            cells = _measure_cells(line)
            if cells and not title_has_unit:
                if table_unit is None:
                    blocked = blocked or "unit-missing"
                elif _unit_count(table_unit) > 1 and cells > 1:
                    blocked = blocked or "unit-ambiguous"  # 여러 단위가 적혔는데 어느 칸의 것인지 알 수 없다
            units.append(Unit(f"L{i}", section, table_unit, text, tuple(covered), blocked is None, blocked))
            continue
        is_list = bool(_LIST.match(line))
        context = intro if is_list and intro else None
        if not is_list:
            intro = line if _INTRO.search(line) else None
        if len(text) > MAX_LINE and blocked is None:
            parts = _split_sentences(text)
            for k, part in enumerate(parts):
                # 나눈 문장 뒤가 예외로 시작하면 붙인다.
                if k + 1 < len(parts) and _CONTINUATION.match(parts[k + 1]):
                    parts[k + 1] = part + " " + parts[k + 1]
                    continue
                units.append(Unit(f"L{i}.{k}", section, context, part, tuple(covered), True))
            continue
        units.append(Unit(f"L{i}", section, context, text, tuple(covered), blocked is None, blocked))
    return units


def covered_by(units: list[Unit], body: str, chunk_text: str) -> list[Unit]:
    """검색된 조각이 실제로 담고 있는 단위(본문 줄이 조각에 그대로 있거나, 긴 줄은 앞뒤 일부가 있는 것)."""
    raw = body.split("\n")
    flat = re.sub(r"\s+", " ", chunk_text)
    out = []
    for unit in units:
        first = re.sub(r"\s+", " ", raw[unit.lines[0]].strip())
        if first in flat or (len(first) > 120 and (first[:60] in flat or first[-60:] in flat)):
            out.append(unit)
    return out


# ── 질문 관련성(최소 확인) ─────────────────────────────────────

_PARTICLES = re.compile(r"(?:은|는|이|가|을|를|에|에서|으로|로|의|도|만|와|과|랑|이랑|까지|부터|이나|나|요|이요|에게|한테|께|처럼|보다)$")
_STOP = frozenset(
    "언제 어떻게 어디 어디서 무엇 무슨 뭐 뭔가 얼마 얼마나 몇 왜 해야 하나요 되나요 있나요 알려 알려줘 알려주세요 주세요 궁금 궁금해요 "
    "하면 되요 돼요 할까요 하는 하고 방법 경우 관련 대해 정도 부산 이사 이사한 이사했어요 그럼 그러면 그리고 혹시 저 제 저는 제가 우리 "
    "있어요 없어요 하나 해요 합니다 인가요 건가요 문의 질문 안내 정보 내용 기준 가능 필요".split()
)


def keywords(text: str) -> set[str]:
    words = set()
    for token in re.findall(r"[가-힣A-Za-z0-9]{2,}", text):
        word = _PARTICLES.sub("", token)
        if len(word) >= 2 and word not in _STOP and not word.isdigit():
            words.add(word)
    return words


def relevant(question: str, unit: Unit, title: str) -> bool:
    """질문의 핵심어(2자 이상, 앞 2자 일치 허용)가 단위·문맥·제목·문서명 중 하나에 있는지. 핵심어가 없으면 판단하지 않는다(True)."""
    words = keywords(question)
    if not words:
        return True
    haystack = " ".join(x for x in (unit.text, unit.context, unit.section, title) if x)
    return any(w in haystack or (len(w) >= 3 and w[:2] in haystack) for w in words)
