"""FR-014 합성 물품 그림(eval/waste_6.json). Windows 기본 이모지 글꼴(Segoe UI Emoji)로 메모리에서 PNG를 만든다. 개인정보 없음."""
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONT = "C:/Windows/Fonts/seguiemj.ttf"


def load() -> list[dict]:
    return json.loads((ROOT / "eval" / "waste_6.json").read_text(encoding="utf-8"))["items"]


def render(item: dict) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    if not Path(FONT).is_file():
        raise RuntimeError("이모지 글꼴이 없어 합성 물품 그림을 만들 수 없습니다(Windows Segoe UI Emoji).")
    image = Image.new("RGB", (400, 300), (238, 236, 230))
    ImageDraw.Draw(image).text((140, 90), chr(int(item["emoji"], 16)), font=ImageFont.truetype(FONT, 109), embedded_color=True)
    out = io.BytesIO()
    image.resize((800, 600)).save(out, format="PNG")
    return out.getvalue()
