"""개인정보 검출·마스킹(AI-REQ-03). 주민등록번호·전화번호·계좌번호·카드번호를 가린다. 날짜·금액·기간·조문 번호는 그대로 둔다.

원문과 검출용 표현을 분리한다.
- 검출용 표현(view): 보이지 않는 문자(제로폭·서식·이음 문자·한글 채움 문자 등)는 지우고, 모든 유니코드 숫자(전각·아랍·수학 기호·원문자 등)를
  0~9로 바꾸고, 글자·숫자가 아닌 문자(공백·문장부호·기호·줄바꿈)는 모두 구분자로 본다. 구분자 종류와 길이는 따지지 않는다.
- 검출은 view에서 숫자 묶음(구분자로 나뉜 숫자열)을 단위로 하고, 가릴 범위는 원문 위치로 되돌려 원문의 그 부분만 바꾼다.
  따라서 공식 문서 원문은 가린 부분 밖에서는 한 글자도 바뀌지 않는다(인용 확인과 어긋나지 않음).
- 판정은 숫자만 모은 값의 형식(전화 국번·주민번호 생년월일·카드 Luhn)과 묶음 구조를 함께 본다. 숫자 뒤의 '일·원' 같은 단위로
  예외를 두지 않는다(단위 예외가 번호를 놓치게 하므로). 앞의 문맥어(전화·계좌·은행명 등)가 있으면 8자리 이상은 가린다.
- 가린 결과는 다시 가려도 같다(멱등). 외부 전송 직전에는 sensitive_in_tree로 남은 번호가 없는지 다시 확인한다.

지원하지 않는 형식(한계): 숫자를 한글·영문 글자로 쓴 경우(공일공, o1o), 글자를 숫자 사이에 끼운 경우(010a1234b5678),
이미지 속 번호, 이름·주소·이메일 같은 번호가 아닌 개인정보. 공공기관 대표번호도 형식이 같으면 가린다(사용자 번호와 구분할 수 없어 안전한 쪽).
"""
import re
import unicodedata
from typing import Any

HIDDEN = "[번호 숨김]"

# 기본 무시 문자(Default_Ignorable_Code_Point)와 화면에 보이지 않는 글자. 검출 때 지운다.
_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
    (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)
_CONTEXT = re.compile(r"(전화|연락|휴대폰|핸드폰|폰|번호|계좌|은행|뱅크|입금|송금|주민|생년월일|카드|tel|phone|account)", re.IGNORECASE)
_BANKS = re.compile(
    r"(국민|신한|우리|하나|농협|기업|산업|수협|부산|경남|대구|광주|전북|제주|SC제일|씨티|우체국|새마을금고|신협|카카오|케이뱅크|토스|KB|NH|IBK)"
    r"(은행|뱅크)?$", re.IGNORECASE,
)
_PHONE = re.compile(
    r"^(?:01[016789]\d{7,8}|02\d{7,8}|0[3-6][1-5]\d{7,8}|070\d{7,8}|050[2-8]\d{7,8}|080\d{7}|1[5-8]\d{6}"
    r"|82(?:0?1[016789]\d{7,8}|0?2\d{7,8}|0?[3-6][1-5]\d{7,8}|0?70\d{7,8}))$"
)
_MAX_WINDOW_GROUPS = 16
_ACCOUNT_JOIN = re.compile(r"\s{0,2}[-‐‑‒–—―−－⎯ㅡ.·]?\s{0,2}")
# 글자로 분류되지만 붙임표처럼 쓰는 문자(한글 자모 'ㅡ'·'ㅣ', 장음 기호 등)
_DASH_LETTERS = frozenset("ㅡㅣーｰ〜")
_CONTEXT_CHARS = 16


def _ignorable(ch: str) -> bool:
    code = ord(ch)
    if unicodedata.category(ch) == "Cf":
        return True
    return any(lo <= code <= hi for lo, hi in _IGNORABLE_RANGES)


def _digit(ch: str) -> str | None:
    if "0" <= ch <= "9":
        return ch
    if unicodedata.category(ch)[0] != "N":
        return None
    value = unicodedata.digit(ch, None)
    return str(value) if value is not None and 0 <= value <= 9 else None


def _view(text: str) -> tuple[str, list[int]]:
    """검출용 표현과, 그 각 글자의 원문 위치. 숫자는 '0'~'9', 글자는 그대로, 그 밖은 ' '."""
    chars: list[str] = []
    where: list[int] = []
    for i, ch in enumerate(text):
        if _ignorable(ch):
            continue
        cat = unicodedata.category(ch)
        if cat[0] == "M":  # 결합 기호(숫자 뒤 키캡 등)는 앞 글자에 붙은 것으로 보고 지운다.
            continue
        digit = _digit(ch)
        if digit is not None:
            chars.append(digit)
        elif cat[0] == "L" and ch not in _DASH_LETTERS:
            chars.append(ch)
        else:
            chars.append(" ")
        where.append(i)
    return "".join(chars), where


def _resident(d: str) -> bool:
    if len(d) != 13:
        return False
    month, day, gender = int(d[2:4]), int(d[4:6]), d[6]
    return 1 <= month <= 12 and 1 <= day <= 31 and gender in "12345678"


def _luhn(d: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(d)):
        n = int(c) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _is_date(groups: list[str]) -> bool:
    """연-월-일(시각) 모양: 2026-11-26, 2026.3.3, 20260201 등"""
    first = groups[0]
    if len(first) == 4 and first[:2] in ("19", "20"):
        rest = groups[1:3]
        return all(len(g) <= 2 for g in rest)
    return len(first) == 8 and first[:2] in ("19", "20") and 1 <= int(first[4:6]) <= 12 and 1 <= int(first[6:8]) <= 31 and len(groups) == 1


def _strong(groups: list[str], plus: bool) -> bool:
    """형식만으로 확실한 번호: 전화·주민등록·카드"""
    d = "".join(groups)
    singles = len(groups) > 3 and all(len(g) == 1 for g in groups)  # 한 글자씩 띄워 쓴 번호
    if _is_date(groups) and not singles:
        return False
    if d[0] == "1" and len(d) == 8 and _PHONE.match(d):
        # 1588-0000 같은 대표번호는 4-4 모양만(시각 18:00 등과 구분)
        return [len(g) for g in groups] in ([8], [4, 4]) or singles
    if _PHONE.match(d) or (plus and _PHONE.match("82" + d.lstrip("0"))):
        # 묶음이 넷 이상이면 모두 4자리 이하여야 전화번호 모양이다(긴 표의 숫자가 우연히 이어진 경우 제외).
        return len(groups) <= 3 or singles or all(len(g) <= 4 for g in groups)
    if _resident(d):
        lengths = [len(g) for g in groups]
        # 생년월일 6자리 뒤에 7자리 한 묶음(앞 6자리는 나뉘어도 됨)
        return lengths in ([13], [6, 7]) or singles or (lengths[-1] == 7 and sum(lengths[:-1]) == 6)
    return 13 <= len(d) <= 19 and _luhn(d) and (len(groups) == 1 or all(len(g) == 4 for g in groups[:-1]))


def _number_signal(d: str, before: str) -> bool:
    """시각처럼 보여도 번호로 볼 근거: 휴대전화 앞자리·전체 길이, 또는 앞의 번호 문맥어"""
    return bool(re.match(r"01[016789]", d) and 10 <= len(d) <= 11) or bool(_CONTEXT.search(before) or _BANKS.search(before.replace(" ", "")))


def _thousands(groups: list[str], joins: list[str]) -> bool:
    """1,000,000 같은 천 단위 쉼표 금액(첫 묶음 1~3자리, 나머지 3자리, 쉼표로만 구분)"""
    return len(groups) >= 2 and 1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]) and all(j.strip() == "," for j in joins)


def _weak(groups: list[str], before: str, joins: list[str]) -> bool:
    """문맥이나 묶음 모양으로 보는 계좌번호. joins는 묶음 사이 원문 구분자(보이지 않는 문자 제외)."""
    d = "".join(groups)
    if _is_date(groups) or _thousands(groups, joins):
        return False  # 날짜·천 단위 금액은 문맥어(입금액 등)가 있어도 번호가 아니다
    if (_CONTEXT.search(before) or _BANKS.search(before.replace(" ", ""))) and len(d) >= 8:
        return True
    # 이름표가 없어도 붙임표·점·공백으로 세 묶음 이상 끊은 10~16자리는 계좌번호 모양으로 본다(표의 '|'·','로 나열한 값은 제외).
    return (10 <= len(d) <= 16 and 3 <= len(groups) <= 5 and all(2 <= len(g) <= 8 for g in groups)
            and all(_ACCOUNT_JOIN.fullmatch(j) for j in joins))


def find_sensitive(text: str) -> list[tuple[int, int]]:
    """가릴 원문 범위 [(시작, 끝)], 겹치지 않게 앞에서부터."""
    view, where = _view(text)
    found: list[tuple[int, int]] = []
    # 글자로 끊기지 않는 숫자·구분자 구간마다 숫자 묶음을 나눈다.
    for span in re.finditer(r"\d[\d ]*\d|\d", view):
        groups = [(m.start() + span.start(), m.end() + span.start()) for m in re.finditer(r"\d+", span.group(0))]
        covered = [False] * len(groups)
        # 연·월·일 세 묶음은 날짜로 보고 다른 번호의 창에 넣지 않는다. 기간 '2026.01.02~2026.12.31'의 '01 02 2026 12'가
        # 휴대전화(010-220-2612) 모양으로 잡혀 원문 기한이 가려지던 문제(혜택 근거 답변 검증 중 발견).
        for k in range(len(groups) - 2):
            y, m, d = (view[a:b] for a, b in groups[k:k + 3])
            if len(y) == 4 and y[:2] in ("19", "20") and len(m) <= 2 and len(d) <= 2 and 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                covered[k] = covered[k + 1] = covered[k + 2] = True
        # 1차: 형식이 확실한 번호. 2차: 1차에서 남은 묶음에서 계좌번호. 가장 긴 범위부터 확인해 번호 전체를 한 번에 가린다.
        for check in ("strong", "weak"):
            i = 0
            while i < len(groups):
                if covered[i]:
                    i += 1
                    continue
                hit = None
                limit = i
                while limit < len(groups) and limit - i < _MAX_WINDOW_GROUPS and not covered[limit]:
                    limit += 1
                for j in range(limit, i, -1):
                    start, end = groups[i][0], groups[j - 1][1]
                    parts = [view[a:b] for a, b in groups[i:j]]

                    def parts_at(k: int) -> str:
                        return view[groups[k][0]:groups[k][1]]
                    joins = [text[where[groups[k][1] - 1] + 1 : where[groups[k + 1][0]]] for k in range(i, j - 1)]
                    before = view[max(0, start - _CONTEXT_CHARS):start]
                    timelike = any((":" in x or "：" in x) and len(parts_at(k)) <= 2 and len(parts_at(k + 1)) <= 2 for k, x in zip(range(i, j - 1), joins))
                    # 시각(19:00) 모양이라도 휴대전화 번호 앞자리이거나 번호 문맥이면 번호를 우선한다(010:12:34:0000).
                    if timelike and not _number_signal("".join(parts), before):
                        continue
                    if check == "strong":
                        ok = _strong(parts, _plus_before(text, where[start]))
                    else:
                        joins = ["".join(c for c in x if not _ignorable(c)) for x in joins]
                        ok = _weak(parts, view[max(0, start - _CONTEXT_CHARS):start], joins)
                    if ok:
                        hit = j
                        break
                if hit:
                    for k in range(i, hit):
                        covered[k] = True
                    found.append((where[groups[i][0]], where[groups[hit - 1][1] - 1] + 1))
                    i = hit
                else:
                    i += 1
    return sorted(found)


def _plus_before(text: str, at: int) -> bool:
    """번호 바로 앞(공백·괄호 무시)에 국가번호 기호 '+'가 있는지"""
    return text[max(0, at - 3):at].replace(" ", "").replace("(", "").endswith("+")


def mask_sensitive(text: str) -> str:
    out, last = [], 0
    for start, end in find_sensitive(text):
        out.append(text[last:start])
        out.append(HIDDEN)
        last = end
    out.append(text[last:])
    return "".join(out)


def has_sensitive(text: str) -> bool:
    return bool(find_sensitive(text))


def mask_tree(value: Any) -> Any:
    """JSON 같은 구조의 모든 문자열을 가린다."""
    if isinstance(value, str):
        return mask_sensitive(value)
    if isinstance(value, dict):
        return {k: mask_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_tree(v) for v in value]
    return value


def sensitive_in_tree(value: Any) -> bool:
    if isinstance(value, str):
        return has_sensitive(value)
    if isinstance(value, dict):
        return any(sensitive_in_tree(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(sensitive_in_tree(v) for v in value)
    return False
