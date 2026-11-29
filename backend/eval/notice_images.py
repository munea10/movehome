"""AI-REQ-04 합성 안내문 그림 만들기(DATA-09 팀 제작 테스트 이미지, 개인정보 없음). 파일로 저장하지 않고 메모리에서 PNG로 만든다."""
import io
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONTS = ("C:/Windows/Fonts/malgun.ttf", "/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/System/Library/Fonts/AppleSDGothicNeo.ttc")


def font_path() -> str | None:
    return next((f for f in FONTS if Path(f).is_file()), None)


def load(name: str = "notice_15") -> list[dict]:
    return json.loads((ROOT / "eval" / f"{name}.json").read_text(encoding="utf-8"))["items"]


def render(item: dict) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    path = font_path()
    if path is None:
        raise RuntimeError("한글 글꼴이 없어 합성 안내문을 그릴 수 없습니다(맑은 고딕·나눔고딕).")
    size = int(item["size"])
    title_font, body_font = ImageFont.truetype(path, size + 8), ImageFont.truetype(path, size)
    gap = int(size * 2.0)
    height = 60 + gap * (len(item["lines"]) + 1)
    image = Image.new("RGB", (1000, height), item["bg"])
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(item["lines"]):
        draw.text((40, 40 + index * gap + (0 if index == 0 else 12)), line, fill="#1b1b1b", font=title_font if index == 0 else body_font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


_YMD = re.compile(r"(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
_MD = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")


def parse_deadline(text: str | None) -> tuple[int | None, int, int] | None:
    """응답 기한 문자열의 마지막 날짜(기간이면 끝 날짜). 연도가 없으면 None."""
    if not text:
        return None
    full = [(m.start(), m.end(), (int(m[1]), int(m[2]), int(m[3]))) for m in _YMD.finditer(text)]
    found = [(start, value) for start, _, value in full]
    # 연·월·일 날짜의 일부가 아닌 '월 일'만 더한다(겹침은 실제 글자 범위로 본다).
    found += [(m.start(), (None, int(m[1]), int(m[2]))) for m in _MD.finditer(text)
              if not any(start <= m.start() < end for start, end, _ in full)]
    return max(found, key=lambda x: x[0])[1] if found else None


def deadline_ok(text: str | None, expected: list[int]) -> bool:
    parsed = parse_deadline(text)
    if parsed is None:
        return False
    year, month, day = parsed
    return (month, day) == (expected[1], expected[2]) and (year is None or year == expected[0])
