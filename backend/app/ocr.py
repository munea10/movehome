"""로컬 OCR과 사진 비식별화(COMP-08 ImageAnalyzer 보조). FR-012·013·014, NFR-003, AI-REQ-03·04.

엔진: RapidOCR 3.10(ONNX Runtime, CPU) + 한국어 인식 모델 korean_PP-OCRv5_rec_mobile(공식 배포 목록의 SHA-256 고정).
- 선택 근거: pip만으로 설치되고(시스템 설치 프로그램·관리자 권한 불필요) 이미 쓰는 onnxruntime을 그대로 쓴다. Tesseract는
  Windows용 설치 프로그램과 kor 학습 데이터를 따로 받아야 한다. 합성 안내문에서 한국어·숫자 줄을 0.95 이상 신뢰도로 읽었다.
- 모델 파일은 OCR_MODEL_DIR(기본 .local/models/ocr, Git 제외)에만 둔다. 실행 중에는 아무것도 내려받지 않는다(파일이 없으면 '사용 불가').
- 사진·인식 원문은 외부로 보내지 않고 저장·로그하지 않는다(줄 수·처리 시간만). 이 코드가 만든 배열·버퍼는 끝나면 0으로 덮어쓴다.
  Python·Pillow·ONNX Runtime 내부에서 생긴 복사본까지 모두 지운다고 보장하지는 않는다.

외부 전송용 비식별화(OcrRedactor)
- 주민등록번호·전화번호·계좌번호(app/privacy.find_sensitive), 번호 문맥어와 숫자가 함께 있는 줄, 숫자가 9개 이상인 줄은 줄 전체를 가린다.
- 신뢰도가 기준 미만인 줄이 하나라도 있거나 OCR이 실패·시간 초과하면 보내지 않는다(OCR 실패를 '개인정보 없음'으로 보지 않는다).
- 얼굴·서명·손글씨·이름·상세주소는 찾지 못한다. 그래서 외부 전송은 IMAGE_EXTERNAL_APPROVED(팀 제작 합성 이미지만 쓰는 검증 환경에서
  B가 승인)일 때만 '신뢰할 수 있음'으로 본다. 일반 사용자 실제 사진의 외부 전송은 이 조건 없이는 열리지 않는다.

로컬 분석(LocalAnalysis): 외부 전송이 막혀 있을 때 사진을 이 컴퓨터 안에서만 처리한다.
- 안내문: OCR 줄에서 제목·기한·준비물을 규칙으로 찾는다. 모든 값은 마스킹한 OCR 원문 그대로다(만들지 않는다). 못 찾으면 '확인 불가'.
- 물품: 로컬에서는 사진 속 물품을 인식하지 못한다. 질문 글에 적은 물품 이름으로만 배출 종류를 정하고, 위험·대형 물품을 생활쓰레기로 바꾸지 않는다.
"""
import io
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.image_input import ImageRejected, ValidatedImage
from app.privacy import find_sensitive, mask_sensitive

logger = logging.getLogger("movehome.ocr")

REC_MODEL = "korean_PP-OCRv5_rec_mobile.onnx"
REC_DICT = "ppocrv5_korean_dict.txt"
REC_MODEL_SHA256 = "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b"
MAX_OCR_SIDE = 2000  # 큰 사진은 이 크기로 줄여 읽는다(인식 시간 제한)
# 방향 분류(use_cls)는 끈다: 합성 안내문에서 큰 제목 줄을 180도로 잘못 돌려 읽지 못했다. 거꾸로 찍은 사진은 바로 세워 다시 올려야 한다.
PAD = 4


class OcrUnavailable(Exception):
    """OCR 엔진·모델이 없거나 실행에 실패했다."""


@dataclass(frozen=True)
class OcrLine:
    text: str  # 인식 원문(외부 전송·저장·로그 금지)
    score: float
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 (원본 사진 좌표)


class LocalOcr:
    """RapidOCR을 처음 쓸 때 한 번만 읽는다. 여러 요청이 동시에 와도 한 번에 하나씩 인식한다(CPU·메모리 제한)."""

    def __init__(self, model_dir: str | Path):
        self._dir = Path(model_dir)
        self._engine = None
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._failed = False

    @property
    def available(self) -> bool:
        if self._failed:
            return False
        try:
            import rapidocr  # noqa: F401
        except ImportError:
            return False
        return (self._dir / REC_MODEL).is_file() and (self._dir / REC_DICT).is_file()

    def _load(self):
        with self._load_lock:
            if self._engine is None:
                if not self.available:
                    raise OcrUnavailable()
                try:
                    from rapidocr import RapidOCR
                    self._engine = RapidOCR(params={
                        "Global.log_level": "error", "Global.max_side_len": MAX_OCR_SIDE, "Global.use_cls": False,
                        "Rec.model_path": str(self._dir / REC_MODEL), "Rec.rec_keys_path": str(self._dir / REC_DICT),
                    })
                except Exception as exc:  # noqa: BLE001 - 모델 손상·런타임 오류. 원문을 남기지 않는다
                    self._failed = True
                    logger.error("ocr_load_failed type=%s", type(exc).__name__)
                    raise OcrUnavailable() from None
        return self._engine

    def read(self, rgb) -> list[OcrLine]:
        engine = self._load()
        started = time.monotonic()
        try:
            with self._run_lock:
                result = engine(rgb)
        except Exception as exc:  # noqa: BLE001
            logger.error("ocr_failed type=%s", type(exc).__name__)
            raise OcrUnavailable() from None
        lines = []
        boxes, texts, scores = getattr(result, "boxes", None), getattr(result, "txts", None), getattr(result, "scores", None)
        if boxes is not None and texts is not None and scores is not None:
            for box, text, score in zip(boxes, texts, scores):
                xs, ys = [float(p[0]) for p in box], [float(p[1]) for p in box]
                lines.append(OcrLine(str(text), float(score), (int(min(xs)), int(min(ys)), int(max(xs)) + 1, int(max(ys)) + 1)))
        lines.sort(key=lambda line: (line.box[1], line.box[0]))
        logger.info("ocr_done lines=%d ms=%.0f", len(lines), (time.monotonic() - started) * 1000)
        return lines


def decode(image: ValidatedImage):
    """메타데이터를 뺀 사본을 실제로 디코딩한다(RGB numpy 배열). 깨진 사진은 IMAGE_CORRUPT로 거부한다."""
    import numpy as np
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 40_000_000
    try:
        with Image.open(io.BytesIO(image.sanitized)) as opened:
            if opened.format not in ("PNG", "JPEG") or opened.size != (image.width, image.height):
                raise ImageRejected("IMAGE_CORRUPT")
            opened.load()
            rgb = np.array(opened.convert("RGB"), dtype=np.uint8)
    except ImageRejected:
        raise
    except Exception:  # noqa: BLE001 - 잘린 파일·잘못된 압축 데이터 등. 파일 내용은 남기지 않는다
        raise ImageRejected("IMAGE_CORRUPT") from None
    return rgb


# ── 개인정보 줄 판정 ──────────────────────────────────────────

_NUMBER_CONTEXT = re.compile(r"(전화|연락|휴대|핸드폰|번호|계좌|은행|입금|송금|주민|생년월일|카드|tel|phone|fax|팩스)", re.IGNORECASE)


def _digits(text: str) -> int:
    return sum(ch.isdigit() for ch in text)


def needs_redaction(text: str) -> bool:
    """줄 전체를 가려야 하는지(보수적으로 판단)."""
    if find_sensitive(text):
        return True
    if _NUMBER_CONTEXT.search(text) and _digits(text) >= 4:
        return True
    return _digits(text) >= 9


@dataclass(frozen=True)
class RedactedImage:
    data: bytearray  # 가린 JPEG 사본(한 변 최대 2,000픽셀)
    width: int
    height: int
    regions: int
    lines: tuple[str, ...]  # 마스킹한 OCR 줄(기한·준비물 원문 대조용, 전송·저장 금지)


def redact(image: ValidatedImage, ocr: LocalOcr, *, min_confidence: float) -> RedactedImage:
    """개인정보로 보이는 줄을 검게 칠한 PNG 사본을 만든다. 판단할 수 없으면 OcrUnavailable."""
    from PIL import Image

    rgb = decode(image)
    copy = None
    try:
        lines = ocr.read(rgb)
        if any(line.score < min_confidence for line in lines):
            logger.warning("ocr_low_confidence lines=%d", sum(line.score < min_confidence for line in lines))
            raise OcrUnavailable()
        copy = rgb.copy()  # 원본 배열이 아닌 별도 사본에 칠한다
        height, width = copy.shape[:2]
        regions = 0
        for line in lines:
            if needs_redaction(line.text):
                x0, y0, x1, y1 = line.box
                copy[max(0, y0 - PAD):min(height, y1 + PAD), max(0, x0 - PAD):min(width, x1 + PAD)] = 0
                regions += 1
        picture = Image.fromarray(copy)
        if max(width, height) > MAX_OCR_SIDE:  # 가린 뒤 줄인다(제공자 요청 크기 제한 20MB 안쪽)
            ratio = MAX_OCR_SIDE / max(width, height)
            picture = picture.resize((max(1, round(width * ratio)), max(1, round(height * ratio))))
        out = io.BytesIO()
        picture.save(out, format="JPEG", quality=90)
        data = bytearray(out.getbuffer())
        out.seek(0)
        out.truncate(0)
        return RedactedImage(data, picture.width, picture.height, regions, tuple(mask_sensitive(line.text) for line in lines))
    finally:
        rgb.fill(0)
        if copy is not None:
            copy.fill(0)


# ── 로컬 안내문·물품 분석(외부 전송 없음) ──────────────────────────

_NOTICE_WORDS = re.compile(r"(안내|통신문|고지|공지|알림|신청|접수|제출|납부|기한|마감|까지|준비물|지참|구비서류|모집|일정)")
_TITLE_WORDS = re.compile(r"(안내|통신문|고지서|공지|알림|안내문|모집)")
_STRONG_DEADLINE = re.compile(r"(기한|마감|납부일|납기|제출일|신청\s*기간|접수\s*기간)")
_DEADLINE_LABEL = re.compile(r"(기한|마감|납부일|납기|제출일|신청\s*기간|접수\s*기간|까지)")
_DATE = re.compile(r"(\d{4}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}\s*일?|\d{1,2}\s*월\s*\d{1,2}\s*일|\d{1,2}\s*[./]\s*\d{1,2}(?!\d))")
_ITEM_LABEL = re.compile(r"(준비물|지참물|지참|구비\s*서류|제출\s*서류|준비\s*서류|가져올\s*것)")
_BULLET = re.compile(r"^\s*(?:[-•·*ㆍ]|\d{1,2}[.)])\s*")
_SPLIT = re.compile(r"\s*[,，、/·ㆍ]\s*")
MAX_POINTS, MAX_ITEMS = 5, 10


def _after_label(text: str, label: re.Pattern) -> str:
    match = label.search(text)
    rest = text[match.end():] if match else text
    rest = rest.lstrip(" :：-")
    return rest.strip()


def notice_from_lines(lines: list[str]) -> dict:
    """마스킹한 OCR 줄(위→아래)에서 안내문 항목을 찾는다. 값은 줄의 일부 그대로이며 없으면 None·빈 목록."""
    title = next((line for line in lines[:3] if _TITLE_WORDS.search(line)), lines[0] if lines else None)
    used = {title}
    deadline = None
    # 기한을 직접 말하는 낱말이 있는 줄을 먼저 보고, 없을 때만 '까지'가 붙은 날짜 줄을 쓴다(사용 기간 등과 헷갈리지 않게).
    for label in (_STRONG_DEADLINE, _DEADLINE_LABEL):
        line = next((x for x in lines if label.search(x) and _DATE.search(x)), None)
        if line is not None:
            deadline = _after_label(line, _STRONG_DEADLINE) or line
            used.add(line)
            break
    items: list[str] = []
    for index, line in enumerate(lines):
        if not _ITEM_LABEL.search(line):
            continue
        used.add(line)
        rest = _after_label(line, _ITEM_LABEL)
        if rest:
            items.extend(part for part in _SPLIT.split(rest) if part)
        else:
            for follow in lines[index + 1:index + 1 + MAX_ITEMS]:
                if not _BULLET.match(follow):
                    break
                used.add(follow)
                items.append(_BULLET.sub("", follow).strip())
        break
    points = [line for line in lines if line not in used][:MAX_POINTS]
    return {"title": title, "keyPoints": points, "deadline": deadline, "items": [i for i in items if i][:MAX_ITEMS]}


# 질문 글의 물품 이름 → 배출 종류. 위험·대형 물품을 먼저 본다(생활쓰레기로 단정하지 않는다).
_ITEM_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("hazardous", ("건전지", "배터리", "보조배터리", "형광등", "폐의약품", "의약품", "알약", "물약", "부탄가스", "가스통", "가스용기",
                   "라이터", "페인트", "수은", "온도계", "살충제", "농약")),
    ("bulky", ("소파", "침대", "매트리스", "장롱", "옷장", "책장", "서랍장", "식탁", "책상", "의자", "냉장고", "세탁기", "에어컨",
               "텔레비전", "TV", "피아노", "자전거", "유모차", "전자레인지", "정수기", "화장대", "거울")),
    ("food", ("음식물", "남은 음식", "먹다 남은", "과일 껍질", "채소", "반찬", "밥")),
    ("recyclable", ("페트병", "플라스틱", "유리병", "빈병", "소주병", "맥주병", "캔", "종이", "박스", "상자", "스티로폼", "비닐",
                    "우유팩", "종이팩", "신문", "고철", "옷", "의류", "헌옷")),
    ("general", ("휴지", "기저귀", "물티슈", "칫솔", "볼펜", "고무장갑", "깨진 그릇", "도자기", "생리대", "담배꽁초")),
)


def item_from_query(query: str | None) -> tuple[str | None, str]:
    """(물품 이름, 배출 종류). 질문에서 찾지 못하면 (None, 'unknown')."""
    if not query:
        return None, "unknown"
    for category, words in _ITEM_CATEGORIES:
        for word in words:
            if word in query:
                return word, category
    return None, "unknown"


def classify_local(lines: list[str], query: str | None) -> str:
    text = " ".join(lines)
    if len(lines) >= 2 and len(_NOTICE_WORDS.findall(text)) >= 2:
        return "notice"
    if item_from_query(query)[0] is not None:
        return "waste"
    return "unknown"
