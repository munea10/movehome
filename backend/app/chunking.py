"""문서 본문을 제목·문단 구조에 맞춰 나눈다. 실제 임베딩 토크나이저로 길이를 재고, 어떤 문구도 버리거나 자르지 않는다."""
import re
from collections.abc import Callable
from dataclasses import dataclass

TARGET_TOKENS = 350
OVERLAP_TOKENS = 50
MIN_BREAK_TOKENS = 220  # 이만큼 찼으면 제목이 바뀔 때 나눈다.
HARD_LIMIT = 480  # 접두사·머리글까지 포함한 상한(모델 최대 512보다 작게)

Count = Callable[[str], int]
_UNIT = re.compile(r"^\(?\s*단\s*위\s*[:：]")
_SENTENCE = re.compile(r"(?<=[.!?다요음함])\s+|(?<=\|)\s+|(?<=,)\s+")


@dataclass(frozen=True)
class Piece:
    index: int
    heading: str | None
    text: str  # 머리글 포함. 검색·근거로 쓰는 문구
    tokens: int  # 'passage: ' 접두사와 특수 토큰 포함


def _split_long(line: str, count: Count, limit: int) -> list[str]:
    """한 줄이 너무 길면 문장·표 칸 → 낱말 순서로 나눈다."""
    if count(line) <= limit:
        return [line]
    parts = [p for p in _SENTENCE.split(line) if p]
    if len(parts) == 1:
        parts = line.split(" ")
    if len(parts) == 1:  # 띄어쓰기도 없으면 반으로 나눈다.
        middle = len(line) // 2
        return _split_long(line[:middle], count, limit) + _split_long(line[middle:], count, limit)
    out: list[str] = []
    current = ""
    for part in parts:
        joined = f"{current} {part}".strip()
        if current and count(joined) > limit:
            out.append(current)
            current = part
        else:
            current = joined
    out.append(current)
    return [piece for chunk in out for piece in (_split_long(chunk, count, limit) if chunk != line else [chunk])]


def split_document(label: str, body: str, count: Count) -> list[Piece]:
    """label: 조각마다 앞에 붙이는 '지역 문서명'. 같은 본문이면 항상 같은 결과를 만든다."""
    pieces: list[Piece] = []
    heading: str | None = None
    unit: str | None = None
    lines: list[tuple[str, bool]] = []  # (문구, 제목 여부)
    start_heading: str | None = None
    start_unit: str | None = None

    def head() -> str:
        first_is_heading = bool(lines) and lines[0][1]
        parts = [f"[{label}]"]
        if start_heading and not first_is_heading:
            parts.append(start_heading)
        if start_unit and start_unit not in (text for text, _ in lines):
            parts.append(start_unit)
        return "\n".join(parts)

    def render(extra: str | None = None) -> str:
        body_lines = [text for text, _ in lines] + ([extra] if extra is not None else [])
        return head() + "\n" + "\n".join(body_lines)

    def flush(overlap: bool, final: bool = False) -> None:
        nonlocal lines, start_heading, start_unit
        # 제목만 모인 상태는 다음 본문과 합친다. 문서 끝이면 제목처럼 쓰인 안내문일 수 있으므로 남긴다.
        if not lines or (not final and all(is_heading for _, is_heading in lines)):
            return
        text = render()
        tokens = count(text)
        if tokens > HARD_LIMIT:
            raise ValueError(f"조각이 너무 깁니다: {tokens}토큰")
        pieces.append(Piece(len(pieces), start_heading, text, tokens))
        kept: list[tuple[str, bool]] = []
        if overlap:
            size = 0
            for text_, is_heading in reversed(lines):
                size += count(text_)
                if is_heading or size > OVERLAP_TOKENS:
                    break
                kept.insert(0, (text_, False))
        lines = kept if len(kept) < len(lines) else []
        start_heading, start_unit = heading, unit

    for raw in body.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            if lines and count(render()) >= MIN_BREAK_TOKENS:
                heading, unit = line[3:], None
                flush(overlap=False)
                lines = []
            heading, unit = line[3:], None
            if not lines:
                start_heading, start_unit = heading, None
            lines.append((line[3:], True))
            continue
        if _UNIT.match(line):
            unit = line
        for part in _split_long(line, count, TARGET_TOKENS - 80):
            if lines and count(render(part)) > TARGET_TOKENS and any(not h for _, h in lines):
                flush(overlap=True)
                if count(render(part)) > HARD_LIMIT:
                    lines = []  # 겹침까지 넣으면 길이를 넘으므로 겹침만 뺀다.
            if not lines:
                start_heading, start_unit = heading, unit
            lines.append((part, False))
    flush(overlap=False, final=True)
    return pieces
