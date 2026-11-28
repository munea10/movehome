"""시험용 합성 이미지(실제 사진·고지서가 아니다). 외부 라이브러리 없이 PNG·JPEG 구조만 만든다."""
import struct
import zlib


def chunk(kind: bytes, data: bytes, crc: int | None = None) -> bytes:
    value = zlib.crc32(kind + data) & 0xFFFFFFFF if crc is None else crc
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", value)


def png(width=8, height=6, *, extra=(), idat=None, ihdr=None, trailing=b"", split=1, color=2) -> bytes:
    channels = {0: 1, 2: 3, 6: 4}[color]
    raw = b"".join(b"\x00" + bytes([(x * 7 + y) % 256 for x in range(width * channels)]) for y in range(height))
    data = zlib.compress(raw) if idat is None else idat
    parts = [chunk(b"IHDR", ihdr or struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0)), *extra]
    size = max(1, len(data) // split + 1)
    parts += [chunk(b"IDAT", data[i:i + size]) for i in range(0, len(data), size)]
    return b"\x89PNG\r\n\x1a\n" + b"".join(parts) + chunk(b"IEND", b"") + trailing


def segment(marker: int, payload: bytes) -> bytes:
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def jpeg(width=16, height=12, *, exif=True, comment=True, sof=0xC0, trailing=b"", eoi=True, scan=b"\x12\x34\xff\x00\x56\xff\xd0\x78") -> bytes:
    parts = [b"\xff\xd8", segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")]
    if exif:
        parts.append(segment(0xE1, b"Exif\x00\x00" + b"MM\x00*" + b"GPS-SYNTHETIC-37.0,129.0"))
    if comment:
        parts.append(segment(0xFE, b"synthetic comment"))
    parts.append(segment(0xDB, b"\x00" + bytes(range(1, 65))))
    parts.append(segment(sof, struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x22\x00\x02\x11\x00\x03\x11\x00"))
    parts.append(segment(0xC4, b"\x00" + bytes([0, 1] + [0] * 14) + b"\x00"))
    parts.append(segment(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") + scan)
    if eoi:
        parts.append(b"\xff\xd9")
    return b"".join(parts) + trailing


def multipart(fields: list[tuple[str, str | None, str | None, bytes]], boundary: str = "SyntheticBoundary123") -> tuple[bytes, str]:
    """(name, filename, content_type, data) 목록 → (본문, Content-Type)."""
    body = b""
    for name, filename, content_type, data in fields:
        disposition = f'form-data; name="{name}"' + (f'; filename="{filename}"' if filename is not None else "")
        body += f"--{boundary}\r\nContent-Disposition: {disposition}\r\n".encode()
        if content_type:
            body += f"Content-Type: {content_type}\r\n".encode()
        body += b"\r\n" + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"
