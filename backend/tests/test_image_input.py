"""사진 입력 검증(FR-012). 합성 이미지만 쓴다(DB·외부 호출 없음)."""
import struct
import tempfile
import zlib

import pytest

from app.image_input import (
    MAX_IMAGE_BYTES, ImageRejected, ImageUpload, parse_form, validate_image, wipe,
)
from tests.images import chunk, jpeg, multipart, png


def upload(data: bytes, declared="image/png", ext="png") -> ImageUpload:
    return ImageUpload(bytearray(data), declared, ext)


def rejected(data: bytes, declared="image/png", ext="png") -> str:
    with pytest.raises(ImageRejected) as caught:
        validate_image(upload(data, declared, ext))
    return caught.value.code


# ── 정상 ───────────────────────────────────────────────────

@pytest.mark.parametrize("split", [1, 3])
def test_valid_png_and_dimensions(split):
    image = validate_image(upload(png(8, 6, split=split)))
    assert (image.format, image.width, image.height, image.had_metadata) == ("png", 8, 6, False)
    assert bytes(image.sanitized) == png(8, 6, split=split)


def test_valid_interlaced_and_rgba_png():
    raw = b""
    # Adam7: 8×6 RGBA 각 패스의 행(필터 0) 바이트 수를 맞춘다
    for x0, y0, dx, dy in ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)):
        w, h = (8 - x0 + dx - 1) // dx, (6 - y0 + dy - 1) // dy
        raw += (b"\x00" + b"\x10" * (w * 4)) * h
    data = png(8, 6, idat=zlib.compress(raw), ihdr=struct.pack(">IIBBBBB", 8, 6, 8, 6, 0, 0, 1), color=6)
    assert validate_image(upload(data)).format == "png"


def test_valid_jpeg_metadata_removed_from_outbound_copy():
    image = validate_image(upload(jpeg(), "image/jpeg", "jpg"))
    assert (image.format, image.width, image.height, image.had_metadata) == ("jpeg", 16, 12, True)
    out = bytes(image.sanitized)
    assert b"Exif" not in out and b"GPS-SYNTHETIC" not in out and b"synthetic comment" not in out
    assert out.startswith(b"\xff\xd8\xff\xe0") and out.endswith(b"\xff\xd9")
    assert validate_image(upload(out, "image/jpeg", "jpeg")).had_metadata is False  # 사본도 유효한 JPEG


def test_png_text_and_exif_chunks_removed():
    data = png(extra=[chunk(b"tEXt", b"Author\x00synthetic-name"), chunk(b"eXIf", b"MM\x00*GPS"), chunk(b"tIME", b"\x07\xea\x0b\x1c\x00\x00\x00")])
    image = validate_image(upload(data))
    out = bytes(image.sanitized)
    assert image.had_metadata and b"synthetic-name" not in out and b"eXIf" not in out and b"tIME" not in out
    assert validate_image(upload(out)).had_metadata is False


def test_trailing_data_is_stripped_not_forwarded():
    image = validate_image(upload(jpeg(trailing=b"SYNTHETIC-MOTION-PAYLOAD"), "image/jpeg", "jpg"))
    assert b"SYNTHETIC-MOTION" not in bytes(image.sanitized) and image.had_metadata
    image = validate_image(upload(png(trailing=b"PK\x03\x04synthetic-zip")))
    assert b"synthetic-zip" not in bytes(image.sanitized)


# ── 형식·위조 ──────────────────────────────────────────────

@pytest.mark.parametrize("data", [
    b"GIF89a" + b"\x00" * 30, b"RIFF\x00\x00\x00\x00WEBPVP8 ", b"%PDF-1.7\n", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"BM" + b"\x00" * 40,
    b"\x00\x00\x00\x18ftypheic", b"MZ\x90\x00",
])
def test_non_jpg_png_content_is_rejected_even_with_png_name(data):
    assert rejected(data) == "IMAGE_TYPE"


@pytest.mark.parametrize(("data", "declared", "ext"), [
    (png(), "image/jpeg", "jpg"),  # PNG 내용을 JPEG으로 위장
    (jpeg(), "image/png", "png"),
    (png(), "image/png", "jpg"),  # 확장자만 다름
    (jpeg(), "image/jpeg", "png"),
    (png(), "image/gif", "png"),
    (png(), "application/octet-stream", "png"),
])
def test_mime_and_extension_spoofing_is_rejected(data, declared, ext):
    assert rejected(data, declared, ext) == "IMAGE_TYPE"


def test_unusual_jpeg_coding_is_rejected():
    assert rejected(jpeg(sof=0xC3), "image/jpeg", "jpg") == "IMAGE_TYPE"  # 무손실 JPEG


def test_animated_png_is_more_than_one_image():
    assert rejected(png(extra=[chunk(b"acTL", struct.pack(">II", 2, 0))])) == "IMAGE_COUNT"


# ── 손상 ───────────────────────────────────────────────────

def _flip(data: bytes, at: int) -> bytes:
    return data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1:]


@pytest.mark.parametrize("make", [
    lambda: png()[:-5],  # 잘린 파일
    lambda: _flip(png(), 40),  # IDAT 내용 변조(CRC 불일치)
    lambda: png(extra=[chunk(b"tEXt", b"x", crc=0)]),  # CRC 오류
    lambda: png(idat=zlib.compress(b"\x00" * 10)),  # 해제 크기 부족
    lambda: png(idat=zlib.compress((b"\x07" + b"\x00" * 24) * 6)),  # 잘못된 행 필터 값
    lambda: png(idat=b"not-zlib-data"),
    lambda: png(ihdr=struct.pack(">IIBBBBB", 8, 6, 3, 2, 0, 0, 0)),  # 허용되지 않는 비트 깊이
    lambda: png(ihdr=struct.pack(">IIBBBBB", 0, 6, 8, 2, 0, 0, 0)),
    lambda: png(extra=[chunk(b"ABCD", b"unknown critical")]),
    lambda: b"\x89PNG\r\n\x1a\n",
])
def test_corrupt_png(make):
    assert rejected(make()) == "IMAGE_CORRUPT"


@pytest.mark.parametrize("make", [
    lambda: jpeg(eoi=False),
    lambda: jpeg()[:40],
    lambda: jpeg(scan=b""),
    lambda: jpeg(width=0),
    lambda: b"\xff\xd8\xff\xd9",
    lambda: b"\xff\xd8\xff\xe0\x00\x10JFIF",  # 길이가 본문보다 길다
])
def test_corrupt_jpeg(make):
    assert rejected(make(), "image/jpeg", "jpg") == "IMAGE_CORRUPT"


# ── 크기·해상도 ────────────────────────────────────────────

def test_oversized_resolution_rejected_before_decompress():
    # 작은 파일이지만 헤더는 2만×2만(4억 픽셀): 압축을 풀기 전에 거부한다.
    assert rejected(png(ihdr=struct.pack(">IIBBBBB", 20_000, 20_000, 8, 2, 0, 0, 0), idat=zlib.compress(b"\x00"))) == "IMAGE_DIMENSIONS"
    assert rejected(jpeg(width=12_000, height=100), "image/jpeg", "jpg") == "IMAGE_DIMENSIONS"
    assert rejected(png(ihdr=struct.pack(">IIBBBBB", 9_000, 9_000, 8, 2, 0, 0, 0), idat=zlib.compress(b"\x00"))) == "IMAGE_DIMENSIONS"


def test_decompression_bomb_is_stopped():
    # 선언 크기(1×1)보다 훨씬 큰 해제 결과
    assert rejected(png(1, 1, idat=zlib.compress(b"\x00" * 5_000_000))) == "IMAGE_CORRUPT"


def test_size_limits():
    assert rejected(b"") == "IMAGE_REQUIRED"
    assert rejected(png() + b"\x00" * MAX_IMAGE_BYTES) == "IMAGE_TOO_LARGE"


# ── multipart ──────────────────────────────────────────────

def test_form_fields_and_filename_not_kept():
    body, ctype = multipart([("image", "내-고지서-홍길동.png", "image/png", png()), ("query", None, None, "기한 알려줘".encode()), ("district", None, None, "동래구".encode())])
    form = parse_form(body, ctype)
    assert (form.query, form.district, form.image.extension, form.image.declared_type) == ("기한 알려줘", "동래구", "png", "image/png")
    assert not hasattr(form.image, "filename") and "홍길동" not in repr(form)


@pytest.mark.parametrize(("fields", "code"), [
    ([("image", "a.png", "image/png", png()), ("image", "b.png", "image/png", png())], "IMAGE_COUNT"),
    ([("query", None, None, b"x")], "IMAGE_REQUIRED"),
    ([("image", None, "image/png", png())], "IMAGE_REQUIRED"),  # 파일이 아닌 값
    ([("image", "a.png", "image/png", b"")], "IMAGE_REQUIRED"),
    ([("image", "a.png", "image/png", png()), ("extra", None, None, b"x")], "INVALID_INPUT"),
    ([("image", "a.png", "image/png", png()), ("query", None, None, b"a"), ("query", None, None, b"b")], "INVALID_INPUT"),
    ([("image", "a.png", "image/png", png()), ("query", "q.txt", "text/plain", b"x")], "INVALID_INPUT"),
    ([("image", "a.png", "image/png", png()), ("query", None, None, b"\xff\xfe")], "INVALID_INPUT"),
])
def test_form_rejections(fields, code):
    body, ctype = multipart(fields)
    with pytest.raises(ImageRejected) as caught:
        parse_form(body, ctype)
    assert caught.value.code == code


@pytest.mark.parametrize("ctype", [None, "application/json", "multipart/form-data", "multipart/form-data; boundary="])
def test_bad_content_type(ctype):
    with pytest.raises(ImageRejected):
        parse_form(b"--x\r\n", ctype)


def test_no_temporary_files_are_created(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("임시 파일을 만들면 안 된다")
    for name in ("SpooledTemporaryFile", "NamedTemporaryFile", "TemporaryFile", "mkstemp"):
        monkeypatch.setattr(tempfile, name, forbidden)
    body, ctype = multipart([("image", "upload.jpg", "image/jpeg", jpeg())])
    validate_image(parse_form(body, ctype).image)


def test_wipe_zeroes_buffers():
    buffer = bytearray(b"synthetic-secret")
    wipe(buffer)
    assert buffer == bytearray(len(b"synthetic-secret"))
