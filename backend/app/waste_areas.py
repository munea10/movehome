"""DATA-04 관리구역 적용 지역 판정(FR-014). 원천 대상지역 문구를 바꾸지 않고, 질의 지역이 그 규칙에 적용되는지만 판정한다.

결과
- applies: 질의 지역이 관리구역명·대상지역에 낱말 단위로 나오고 제외 부분에 들지 않는다.
- excluded: 질의 지역이 원천이 '제외'로 표시한 부분에 나온다 → 적용 가능한 규칙으로 돌려주지 않는다.
- uncertain: 표기가 줄여 쓴 형태(예: '부곡1,4동', '보수'), 같은 낱말 안의 부분 제외(예: '용호동(LG메트로1단지 제외)'),
  '…제외' 뒤 나머지 지역이 적용 대상인 규칙처럼 문구만으로 확정할 수 없으면 '확인 필요'.
- None: 관련 없음.

단순 부분 문자열 일치는 쓰지 않는다('부리'는 '동부리'와 일치하지 않는다).
"""
import re
import unicodedata

_DELIM = r"\s,+/·ㆍ()\[\]:※、.~\-"
# 지역 외 추가 적용 조건(주거 형태·건물·업소). 대상지역에 있으면 동 이름 일치만으로 applies라고 하지 않는다.
_CONDITION = re.compile(r"공동주택|일반주택|단독주택|아파트|맨션|빌라|연립|다세대|단지|업소|상가|공장|사업장|오피스텔")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def _token(term: str) -> re.Pattern:
    return re.compile(rf"(?:^|[{_DELIM}]){re.escape(term)}(?=$|[{_DELIM}])")


def _numbers(text: str) -> set[int]:
    """'1,4' → {1, 4}, '1~3' → {1, 2, 3}, '1.3' → {1, 3}."""
    found: set[int] = set()
    for part in re.split(r"\s*[,.·ㆍ]\s*", text.strip()):
        rng = re.fullmatch(r"(\d+)\s*~\s*(\d+)", part)
        if rng and int(rng.group(1)) <= int(rng.group(2)) <= int(rng.group(1)) + 20:
            found.update(range(int(rng.group(1)), int(rng.group(2)) + 1))
        elif part.isdigit():
            found.add(int(part))
    return found


class _Loose:
    """줄여 쓴 표기 일치. '부곡4동' ↔ '부곡1,4동'(번호 목록에 4가 있을 때만), '장림1동' ↔ '장림2동'은 일치 아님,
    '보수동' ↔ 낱말 '보수', 번호 없는 '장림동' ↔ '장림1동'(동의 일부)."""

    def __init__(self, term: str):
        m = re.fullmatch(r"(.+?)(\d+)?(동|리|읍|면|가)", term)
        self.base = m.group(1) if m and len(m.group(1)) >= 2 else None
        self.number = int(m.group(2)) if m and m.group(2) else None
        if self.base:
            self.pattern = re.compile(
                rf"(?:^|[{_DELIM}]){re.escape(self.base)}\s*(\d+(?:\s*[,.·ㆍ~]\s*\d+)*)?\s*(?:동|리)?(?=$|[{_DELIM}]|\d|동|리)"
            )

    def search(self, text: str) -> bool:
        if not self.base:
            return False
        for m in self.pattern.finditer(text):
            listed = _numbers(m.group(1)) if m.group(1) else set()
            if self.number is None or not listed or self.number in listed:
                return True
        return False


def _loose(term: str) -> _Loose | None:
    loose = _Loose(term)
    return loose if loose.base else None


def _segments(text: str) -> tuple[str, list[str], bool]:
    """(적용 부분, 제외 범위 목록, 나머지 지역 적용 여부 불명)."""
    text = text.translate(str.maketrans("[]", "()"))
    if "제외" not in text:
        return text, [], False
    excluded: list[str] = []
    rest = text
    # 1) 괄호 안 제외: '용호동(LG메트로1단지 제외)' → 괄호 안 앞부분이 제외
    for m in re.finditer(r"\(([^()]*?)\s*제외\s*\)", text):
        excluded.append(m.group(1))
    rest = re.sub(r"\([^()]*?\s*제외\s*\)", "(§일부§)", rest)
    if "제외" not in rest:
        return rest, excluded, False
    # 2) '제외 : 목록' 또는 '※ 제외 : 목록' → 뒤가 제외
    m = re.search(r"※?\s*제외\s*[:：]\s*(.+)$", rest, re.S)
    if m:
        excluded.append(m.group(1))
        return rest[: m.start()], excluded, False
    # 3) '목록 제외 (…)' / '목록)제외 …' → 앞이 제외, 적용 지역은 문구에 없다(관리구역의 나머지)
    m = re.search(r"제외", rest)
    excluded.append(rest[: m.start()])
    return rest[m.end():], excluded, True


# applies는 대상지역 문구 전체를 '지역명 목록'으로 완전히 해석했을 때만 준다(보수적 판정).
# 지역명 = 한글 + (선택) 번호 목록 + 행정 접미사. '일부'·'101번지'·'학교만'·'한정'처럼 해석하지 못한 낱말이 하나라도 있으면
# 문구 전체의 범위를 확정할 수 없으므로 uncertain. 예외 목록을 늘리는 방식이 아니라 '해석된 것만 확정'하는 방식이다.
_NAME = r"[가-힣]+(?:\d+(?:[#~]\d+)*)?(?:동|리|읍|면|가|구|군)"
_ELEMENT = re.compile(rf"({_NAME})(?:\((.*)\))?(§P§)?")
_SEP = set("+,/、 ")
_KNOWN_ALIASES = {"부민(부용)동": "부민동"}  # 원천의 확인된 병기만 허용한다.


def _prepare(text: str) -> str:
    s = re.sub(r"\(§일부§\)", "§P§", _norm(text))
    s = re.sub(r"(\d)\s*[,.·ㆍ]\s*(?=\d)", r"\1#", s)  # 번호 목록 '1,4'·'1·2'·'1.3' → '1#4'
    s = re.sub(r"([가-힣])\s+(?=\d)", r"\1", s)  # '괴정 1~3동' → '괴정1~3동'
    s = re.sub(r"\s*~\s*", "~", s)
    for alias, canonical in _KNOWN_ALIASES.items():
        s = _token(alias).sub(lambda match: match[0][:-len(alias)] + canonical, s)
    return s.strip()


def _split(text: str, separators: set[str] = _SEP) -> list[str] | None:
    """괄호 깊이를 지키며 구분자(+ , / 、 공백)로 나눈다. 괄호가 맞지 않으면 None."""
    parts, buf, depth = [], [], 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
        if depth == 0 and ch in separators:
            if buf:
                parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if depth != 0:
        return None
    if buf:
        parts.append("".join(buf))
    return parts


def _parse(text: str) -> list[tuple[str, list[str], bool]] | None:
    """[(지역명, 하위 지역명 목록, 일부 제외)] 또는 해석 실패 시 None."""
    parts = _split(_prepare(text))
    if parts is None:
        return None
    elements = []
    for part in parts:
        m = _ELEMENT.fullmatch(part)
        if not m:
            return None
        children: list[str] = []
        if m.group(2) is not None:
            inner = _split(m.group(2))
            if not inner or any(not re.fullmatch(_NAME, c) for c in inner):
                return None
            children = inner
        elements.append((m.group(1), children, bool(m.group(3))))
    return elements


def _strict(q: str, area: str, included: str) -> tuple[str, str | None]:
    if not included.strip():
        # 대상지역 문구가 없고 관리구역명만 일치(예: 관리구역명 '해운대구')
        return ("applies", None) if re.fullmatch(_NAME, _prepare(area)) and _prepare(area) == q else \
            ("uncertain", "대상지역 문구 없음")
    elements = _parse(included)
    if elements is None:
        return "uncertain", "원천 대상지역 문구를 완전히 해석하지 못함(원문 확인)"
    for name, children, partial in elements:
        if q == name:
            if children:
                return "uncertain", "하위 지역 일부로 제한된 규칙(원문 확인)"
            if partial:
                return "uncertain", "해당 지역 안의 일부가 제외됨"
            return "applies", None
        if q in children:
            return ("uncertain", "해당 지역 안의 일부가 제외됨") if partial else ("applies", None)
    return "uncertain", "관리구역명만 일치(대상지역 목록에 없음)"


def _balanced(text: str) -> bool:
    pending = []
    closing = {")": "(", "]": "["}
    for ch in text:
        if ch in closing.values():
            pending.append(ch)
        elif ch in closing and (not pending or pending.pop() != closing[ch]):
            return False
    return not pending


def _mentions(text: str, exact: re.Pattern, loose: _Loose | None) -> bool:
    # '초량(일부)동'을 초량동 관련 문구로만 찾는다. 판정용 지역명으로는 사용하지 않는다.
    joined = re.sub(r"(?<=[가-힣])(?:\([^()]*\)|\[[^\[\]]*\])(?=[동리읍면가])", "", text)
    return bool(exact.search(text) or exact.search(joined) or (loose and loose.search(text)))


def _excluded_scope(q: str, scopes: list[str], exact: re.Pattern, loose: _Loose | None) -> str | None:
    uncertain = False
    for scope in scopes:
        # 쉼표 등으로 나뉜 각 절을 검사하되, 한 절 안의 '초량동 일부' 같은 조건을 이름에서 떼지 않는다.
        for part in _split(_prepare(scope), _SEP - {" "}) or ():
            elements = _parse(part)
            if elements is None:
                if part == q and _CONDITION.search(q):  # 지역이 아닌 명시된 건물 등의 이름 자체를 질의함
                    return "excluded"
                uncertain |= _mentions(part, exact, loose)
                continue
            for name, children, partial in elements:
                if not partial and (q in children or (q == name and not children)):
                    return "excluded"
                if q == name or q in children:
                    uncertain = True
            uncertain |= _mentions(part, exact, loose)
    return "uncertain" if uncertain else None


def _whole_district(district: str, area: str, target: str) -> bool:
    """대상지역(없으면 관리구역명)이 구·군 이름 하나뿐(예: '해운대구', '부산광역시 연제구')인 구·군 전체 규칙."""
    text = re.sub(r"\s+", "", target or area)
    text = re.sub(r"^부산(?:광역)?시", "", text)
    return bool(district) and text == district


def classify(query: str, management_area: str | None, target_area: str | None,
             district: str | None = None) -> tuple[str | None, str | None]:
    """(판정, 사유). district는 조회 중인 구·군 이름(구·군 전체 규칙 판정에만 쓴다)."""
    q = re.sub(r"\s+", "", _norm(query))
    if not q:
        return None, None
    area, target = _norm(management_area or ""), _norm(target_area or "")
    exact, loose = _token(q), _loose(q)
    if not _balanced(target) or not _balanced(area):
        if _mentions(target, exact, loose) or _mentions(area, exact, loose):
            return "uncertain", "원천 문구의 괄호가 맞지 않아 범위를 확정할 수 없음(원문 확인)"
        return None, None
    if district and _whole_district(district, area, target):
        # 구·군 전체 규칙: 구·군 이름 질의는 적용. 동·리 이름은 지명 사전이 없어 그 구·군 소속인지 확인할 수 없으므로 uncertain.
        if q == district or q == f"부산광역시{district}":
            return "applies", None
        if re.fullmatch(_NAME, q):
            return "uncertain", f"{district} 전체에 적용되는 규칙(조회 지역의 {district} 소속은 원문·주소로 확인)"
        return None, None
    included, excluded, remainder_unknown = _segments(target)
    exclusion = _excluded_scope(q, excluded, exact, loose)
    if exclusion == "excluded":
        return "excluded", "원천 대상지역에 제외로 표시"
    if exclusion == "uncertain":
        return "uncertain", "제외 범위가 지역의 일부이거나 원문 확인 필요"
    if "(§일부§)" in included and re.search(rf"{re.escape(q)}\((§일부§)\)", re.sub(r"\s+", "", included)):
        return "uncertain", "해당 지역 안의 일부가 제외됨"
    if exact.search(included) or exact.search(area):
        conditions = sorted({m.group(0) for m in _CONDITION.finditer(included)})
        if conditions:
            # 동 이름이 맞아도 주거 형태·특정 건물 등 원천의 추가 조건을 충족하는지는 알 수 없다.
            return "uncertain", f"원천 적용 조건 확인 필요({'·'.join(conditions)})"
        return _strict(q, area, included)
    if _mentions(included, exact, loose) or _mentions(area, exact, loose):
        return "uncertain", "지역 표기 또는 적용 범위 확인 필요"
    if remainder_unknown and (exact.search(area) or not area.strip()):
        return "uncertain", "제외 지역 외 나머지에 적용되는 규칙"
    return None, None
