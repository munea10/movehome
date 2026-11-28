"""사진 질문 입력 검증(FR-012, NFR-003, AI-REQ-03, COMP-08 ImageAnalyzer의 입력 단계).

- multipart 본문을 메모리에서 직접 나눈다. 프레임워크 폼 파서(python-multipart·SpooledTemporaryFile)를 쓰지 않으므로
  서버가 디스크에 임시 업로드 파일을 만들지 않는다. 본문 크기는 RequestMiddleware가 11MB로 먼저 막는다.
- 파일 이름은 확장자 비교에만 쓰고 저장·로그·응답에 남기지 않는다. 파트의 Content-Type·확장자와 실제 내용(시그니처·구조)이 모두 맞아야 한다.
- PNG: 모든 청크의 CRC, IHDR 값, 연속 IDAT, IEND, 압축 해제 크기(해제 상한 = 예상 크기)와 행 필터 값을 확인한다. 애니메이션 PNG는 거부한다.
- JPEG: 표지(SOI·SOF·DQT·SOS·EOI) 구조와 세그먼트 길이, 크기를 확인한다. 엔트로피 부호화 데이터 자체는 해독하지 않는다(한계).
- 해상도: 한 변 10,000픽셀·전체 4,000만 픽셀 이하(압축 폭탄·과도한 메모리 사용 방지).
- 메타데이터: 외부로 보낼 수 있는 사본(sanitized)에서는 PNG 보조 청크(tEXt·zTXt·iTXt·eXIf·tIME 등)와 JPEG APP1~13·15·COM,
  끝 뒤에 붙은 데이터를 뺀다. 원본·사본 모두 요청이 끝나면 wipe()로 0으로 덮어쓴다(파이썬이 만든 다른 복사본까지 보장하지는 못함).
"""
import re
import struct
import zlib
from dataclasses import dataclass, field

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_SIDE = 10_000
MAX_PIXELS = 40_000_000
MAX_TEXT_FIELD_BYTES = 4_000
MAX_PARTS = 5
MAX_PART_HEADER = 1_024
FIELDS = ("image", "query", "district")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB"}
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))

# 외부 사본에 남기는 JPEG 세그먼트: APP0(JFIF)·APP14(Adobe 색 변환)와 영상 해독에 필요한 표지만
_JPEG_DROP = {*range(0xE1, 0xEE), 0xEF, 0xFE}
_JPEG_SOF = {0xC0, 0xC1, 0xC2}
_JPEG_OTHER_SOF = {0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}

_DISPOSITION = re.compile(r'^form-data(?:;\s*name="(?P<name>[A-Za-z]{1,20})")(?:;\s*filename="(?P<filename>[^"\r\n]{0,255})")?\s*$')


class ImageRejected(Exception):
    """사용자에게 알릴 거부 사유. code는 errors.MESSAGES의 키다(파일 내용·이름은 담지 않는다)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


STATUS = {
    "IMAGE_REQUIRED": 400, "IMAGE_COUNT": 400, "IMAGE_TYPE": 415, "IMAGE_TOO_LARGE": 413, "IMAGE_CORRUPT": 400,
    "IMAGE_DIMENSIONS": 400, "INVALID_INPUT": 400,
}


def wipe(buffer: bytearray | None) -> None:
    if buffer is not None:
        buffer[:] = b"\x00" * len(buffer)


@dataclass
class ImageUpload:
    """검증 전 사진 파트. data는 이 요청만의 복사본이다."""
    data: bytearray
    declared_type: str | None
    extension: str | None


@dataclass
class FormInput:
    image: ImageUpload | None = None
    query: str | None = None
    district: str | None = None
    _seen: set = field(default_factory=set)

    def wipe(self) -> None:
        if self.image is not None:
            wipe(self.image.data)


@dataclass
class ValidatedImage:
    format: str  # "png" | "jpeg"
    width: int
    height: int
    had_metadata: bool
    sanitized: bytearray  # 메타데이터를 뺀 사본. 외부 전송은 이 사본(그것도 로컬 비식별화를 거친 뒤)만 가능하다.

    def wipe(self) -> None:
        wipe(self.sanitized)


# ── multipart ─────────────────────────────────────────────

def boundary_of(content_type: str | None) -> bytes:
    if not content_type:
        raise ImageRejected("INVALID_INPUT")
    kind, _, params = content_type.partition(";")
    if kind.strip().lower() != "multipart/form-data":
        raise ImageRejected("INVALID_INPUT")
    for param in params.split(";"):
        key, _, value = param.strip().partition("=")
        if key.lower() == "boundary":
            value = value.strip().strip('"')
            if 1 <= len(value) <= 70 and re.fullmatch(r"[0-9A-Za-z'()+_,\-./:=? ]+", value) and not value.endswith(" "):
                return value.encode("ascii")
    raise ImageRejected("INVALID_INPUT")


def parse_form(body: bytes | bytearray, content_type: str | None) -> FormInput:
    """image(파일 1개, 필수)·query·district(선택)만 받는다. 모르는 필드·중복 필드·형식 오류는 거부한다."""
    boundary = boundary_of(content_type)
    view = memoryview(body)
    dash = b"--" + boundary
    if not bytes(view[: len(dash)]) == dash:
        raise ImageRejected("INVALID_INPUT")
    form = FormInput()
    pos, parts = len(dash), 0
    try:
        while True:
            tail = bytes(view[pos: pos + 2])
            if tail == b"--":
                break  # 끝 구분자(뒤의 맺음말은 무시)
            if tail != b"\r\n":
                raise ImageRejected("INVALID_INPUT")
            parts += 1
            if parts > MAX_PARTS:
                raise ImageRejected("INVALID_INPUT")
            start = pos + 2
            header_end = body.find(b"\r\n\r\n", start, start + MAX_PART_HEADER + 4)
            if header_end < 0:
                raise ImageRejected("INVALID_INPUT")
            headers = _headers(bytes(view[start:header_end]))
            content_start = header_end + 4
            end = body.find(b"\r\n" + dash, content_start)
            if end < 0:
                raise ImageRejected("INVALID_INPUT")
            _accept(form, headers, view[content_start:end])
            pos = end + 2 + len(dash)
    finally:
        view.release()
    if form.image is None:
        raise ImageRejected("IMAGE_REQUIRED")
    return form


def _headers(raw: bytes) -> dict[str, str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImageRejected("INVALID_INPUT") from None
    headers: dict[str, str] = {}
    for line in text.split("\r\n"):
        name, sep, value = line.partition(":")
        name = name.strip().lower()
        if not sep or name in headers or name not in ("content-disposition", "content-type"):
            raise ImageRejected("INVALID_INPUT")
        headers[name] = value.strip()
    return headers


def _accept(form: FormInput, headers: dict[str, str], content: memoryview) -> None:
    match = _DISPOSITION.match(headers.get("content-disposition", ""))
    if not match:
        raise ImageRejected("INVALID_INPUT")
    name, filename = match["name"], match["filename"]
    if name not in FIELDS:
        raise ImageRejected("INVALID_INPUT")
    if name == "image":
        if name in form._seen:
            raise ImageRejected("IMAGE_COUNT")
        form._seen.add(name)
        if filename is None:
            raise ImageRejected("IMAGE_REQUIRED")
        if len(content) == 0:
            raise ImageRejected("IMAGE_REQUIRED")
        if len(content) > MAX_IMAGE_BYTES:
            raise ImageRejected("IMAGE_TOO_LARGE")
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else None
        form.image = ImageUpload(bytearray(content), (headers.get("content-type") or "").lower() or None, ext)
        return
    if name in form._seen or filename is not None or "content-type" in headers and not headers["content-type"].lower().startswith("text/plain"):
        raise ImageRejected("INVALID_INPUT")
    form._seen.add(name)
    if len(content) > MAX_TEXT_FIELD_BYTES:
        raise ImageRejected("INVALID_INPUT")
    try:
        value = bytes(content).decode("utf-8")
    except UnicodeDecodeError:
        raise ImageRejected("INVALID_INPUT") from None
    setattr(form, name, value)


# ── 사진 내용 ───────────────────────────────────────────────

def sniff(data: bytes | bytearray) -> str | None:
    if data[:8] == PNG_SIGNATURE:
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    return None


_DECLARED = {"png": {"image/png"}, "jpeg": {"image/jpeg", "image/jpg", "image/pjpeg"}}
_EXTENSIONS = {"png": {"png"}, "jpeg": {"jpg", "jpeg"}}


def validate_image(upload: ImageUpload) -> ValidatedImage:
    data = upload.data
    if not data:
        raise ImageRejected("IMAGE_REQUIRED")
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageRejected("IMAGE_TOO_LARGE")
    kind = sniff(data)
    if kind is None:
        raise ImageRejected("IMAGE_TYPE")
    # MIME·확장자 위조: 선언한 형식과 실제 내용이 다르면 거부한다(둘 다 없으면 내용만 본다).
    if upload.declared_type is not None and upload.declared_type not in _DECLARED[kind]:
        raise ImageRejected("IMAGE_TYPE")
    if upload.extension is not None and upload.extension not in _EXTENSIONS[kind]:
        raise ImageRejected("IMAGE_TYPE")
    try:
        return _png(data) if kind == "png" else _jpeg(data)
    except ImageRejected:
        raise
    except (struct.error, IndexError, ValueError, zlib.error, OverflowError):
        raise ImageRejected("IMAGE_CORRUPT") from None


def _check_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise ImageRejected("IMAGE_CORRUPT")
    if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
        raise ImageRejected("IMAGE_DIMENSIONS")


def _png_expected(width: int, height: int, bits_per_pixel: int, interlace: int) -> list[tuple[int, int]]:
    """(행 수, 행 바이트 수) 목록. 각 행 앞에 필터 1바이트가 붙는다."""
    if interlace == 0:
        return [(height, (width * bits_per_pixel + 7) // 8)]
    out = []
    for x0, y0, dx, dy in _ADAM7:
        w = (width - x0 + dx - 1) // dx if width > x0 else 0
        h = (height - y0 + dy - 1) // dy if height > y0 else 0
        if w and h:
            out.append((h, (w * bits_per_pixel + 7) // 8))
    return out


def _png(data: bytearray) -> ValidatedImage:
    pos, out = 8, bytearray(PNG_SIGNATURE)
    seen_ihdr = seen_iend = had_meta = False
    idat_done = seen_idat = False
    idat = zlib.decompressobj()
    width = height = 0
    rows: list[tuple[int, int]] = []
    expected = produced = 0
    filters_ok = True
    head = bytearray()  # 아직 행 경계로 나누지 못한 해제 결과
    row_index = 0
    row_plan: list[int] = []
    while pos < len(data):
        if seen_iend:
            had_meta = True  # IEND 뒤에 붙은 데이터: 사본에서 뺀다
            break
        if pos + 12 > len(data):
            raise ImageRejected("IMAGE_CORRUPT")
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = bytes(data[pos + 4:pos + 8])
        if length > 0x7FFFFFFF or pos + 12 + length > len(data) or not re.fullmatch(rb"[A-Za-z]{4}", kind):
            raise ImageRejected("IMAGE_CORRUPT")
        chunk = data[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        if zlib.crc32(kind + chunk) & 0xFFFFFFFF != crc:
            raise ImageRejected("IMAGE_CORRUPT")
        if not seen_ihdr:
            if kind != b"IHDR" or length != 13:
                raise ImageRejected("IMAGE_CORRUPT")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunk)
            if color not in _PNG_DEPTHS or depth not in _PNG_DEPTHS[color] or compression or filtering or interlace not in (0, 1):
                raise ImageRejected("IMAGE_CORRUPT")
            _check_size(width, height)
            rows = _png_expected(width, height, depth * _PNG_CHANNELS[color], interlace)
            expected = sum(h * (1 + rb) for h, rb in rows)
            row_plan = [rb for h, rb in rows for _ in range(h)]
            seen_ihdr = True
        elif kind == b"IHDR":
            raise ImageRejected("IMAGE_CORRUPT")
        elif kind in (b"acTL", b"fcTL", b"fdAT"):
            raise ImageRejected("IMAGE_COUNT")  # 애니메이션 PNG(여러 장)
        elif kind == b"IDAT":
            if idat_done:
                raise ImageRejected("IMAGE_CORRUPT")  # IDAT는 연속해야 한다
            seen_idat = True
            feed = bytes(chunk)
            while feed:
                # 1MB씩 푼다. 예상 크기를 넘는 순간 멈춘다(압축 폭탄 포함).
                piece = idat.decompress(feed, 1 << 20)
                feed = idat.unconsumed_tail
                produced += len(piece)
                if produced > expected or (idat.eof and feed):
                    raise ImageRejected("IMAGE_CORRUPT")
                # 각 행의 첫 바이트(필터 종류 0~4)를 확인하고 지나간 행은 버린다(메모리 사용 제한).
                buf, i = head + piece, 0
                while row_index < len(row_plan) and len(buf) - i >= 1 + row_plan[row_index]:
                    if buf[i] > 4:
                        filters_ok = False
                    i += 1 + row_plan[row_index]
                    row_index += 1
                head = buf[i:]
                if not piece:
                    break
        elif kind == b"IEND":
            if length:
                raise ImageRejected("IMAGE_CORRUPT")
            seen_iend = True
        elif kind not in _PNG_KEEP:
            if (kind[0] & 0x20) == 0:
                raise ImageRejected("IMAGE_CORRUPT")  # 모르는 필수 청크
            had_meta = True  # 보조 청크(글·시각·EXIF·색 프로필 등)는 사본에서 뺀다
        if kind != b"IDAT" and seen_idat:
            idat_done = True
        if kind in _PNG_KEEP:
            out += data[pos:pos + 12 + length]
        pos += 12 + length
    if not (seen_ihdr and seen_iend) or produced != expected or not idat.eof or idat.unused_data or not filters_ok or row_index != len(row_plan):
        wipe(out)
        raise ImageRejected("IMAGE_CORRUPT")
    return ValidatedImage("png", width, height, had_meta, out)


def _jpeg(data: bytearray) -> ValidatedImage:
    pos, out = 2, bytearray(b"\xff\xd8")
    width = height = 0
    had_meta = seen_sof = seen_dqt = seen_sos = seen_eoi = False
    while pos < len(data):
        if data[pos] != 0xFF:
            raise ImageRejected("IMAGE_CORRUPT")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1  # 채움 바이트
        if pos >= len(data):
            raise ImageRejected("IMAGE_CORRUPT")
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            seen_eoi = True
            out += b"\xff\xd9"
            if pos < len(data):
                had_meta = True  # EOI 뒤에 붙은 데이터(모션 사진 등): 사본에서 뺀다
            break
        if marker in (0xD8, 0x00) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            raise ImageRejected("IMAGE_CORRUPT")
        if pos + 2 > len(data):
            raise ImageRejected("IMAGE_CORRUPT")
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        if length < 2 or pos + length > len(data):
            raise ImageRejected("IMAGE_CORRUPT")
        segment = data[pos + 2:pos + length]
        if marker in _JPEG_OTHER_SOF:
            raise ImageRejected("IMAGE_TYPE")  # 무손실·산술 부호화 등 일반 사진이 아닌 JPEG
        if marker in _JPEG_SOF:
            if seen_sof or len(segment) < 6:
                raise ImageRejected("IMAGE_CORRUPT")
            precision, height, width, components = struct.unpack(">BHHB", segment[:6])
            if precision != 8 or components not in (1, 3, 4) or len(segment) != 6 + 3 * components:
                raise ImageRejected("IMAGE_CORRUPT")
            _check_size(width, height)
            seen_sof = True
        elif marker == 0xDB:
            seen_dqt = True
        if marker in _JPEG_DROP:
            had_meta = True
        else:
            out += bytes((0xFF, marker)) + data[pos:pos + length]
        pos += length
        if marker == 0xDA:
            if not seen_sof:
                raise ImageRejected("IMAGE_CORRUPT")
            start = pos
            # 엔트로피 부호화 데이터: FF00(이스케이프)·RST 표지 외의 표지가 나올 때까지
            while True:
                found = data.find(b"\xff", pos)
                if found < 0 or found + 1 >= len(data):
                    raise ImageRejected("IMAGE_CORRUPT")
                nxt = data[found + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7 or nxt == 0xFF:
                    pos = found + (1 if nxt == 0xFF else 2)
                    continue
                pos = found
                break
            if pos == start:
                raise ImageRejected("IMAGE_CORRUPT")
            out += data[start:pos]
            seen_sos = True
    if not (seen_sof and seen_dqt and seen_sos and seen_eoi):
        wipe(out)
        raise ImageRejected("IMAGE_CORRUPT")
    return ValidatedImage("jpeg", width, height, had_meta, out)
