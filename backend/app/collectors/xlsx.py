"""최소 XLSX(Office Open XML) 읽기. 공식 원천 파일의 첫 시트를 문자열 표로만 읽는다(수식·서식은 무시).

외부 라이브러리 없이 표준 라이브러리만 쓴다. 원천 파일은 신뢰하지 않는 입력으로 보고
압축 해제 크기 상한, DTD·ENTITY 선언 거부(XML 폭탄·외부 엔티티 방지), 셀 수 상한을 둔다.
"""
import re
import zipfile
from io import BytesIO
from xml.etree import ElementTree as ET

from . import CollectError

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MAX_CELLS = 2_000_000
_REF = re.compile(r"([A-Z]{1,3})(\d+)")


def _xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    try:
        info = archive.getinfo(name)
    except KeyError:
        raise CollectError("SOURCE_FORMAT") from None
    if info.file_size > MAX_UNCOMPRESSED:
        raise CollectError("SOURCE_TOO_LARGE")
    data = archive.read(info)
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data.upper():
        raise CollectError("SOURCE_FORMAT")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise CollectError("SOURCE_FORMAT") from None


def _col(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_first_sheet(content: bytes) -> list[list[str]]:
    """첫 시트의 행 목록(각 행은 열 순서의 문자열, 빈 셀은 ''). 형식이 아니면 CollectError('SOURCE_FORMAT')."""
    try:
        archive = zipfile.ZipFile(BytesIO(content))
    except zipfile.BadZipFile:
        raise CollectError("SOURCE_FORMAT") from None
    if sum(i.file_size for i in archive.infolist()) > MAX_UNCOMPRESSED * 2:
        raise CollectError("SOURCE_TOO_LARGE")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.namelist():
        for si in _xml(archive, "xl/sharedStrings.xml").findall("m:si", _NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
    workbook = _xml(archive, "xl/workbook.xml")
    sheet = workbook.find("m:sheets/m:sheet", _NS)
    if sheet is None:
        raise CollectError("SOURCE_FORMAT")
    rel_id = sheet.get(f"{{{_REL_NS}}}id")
    target = "xl/worksheets/sheet1.xml"
    if "xl/_rels/workbook.xml.rels" in archive.namelist():
        for rel in _xml(archive, "xl/_rels/workbook.xml.rels"):
            if rel.get("Id") == rel_id and rel.get("Target"):
                t = rel.get("Target").lstrip("/")
                target = t if t.startswith("xl/") else f"xl/{t}"
    rows: list[list[str]] = []
    cells = 0
    for row in _xml(archive, target).iterfind("m:sheetData/m:row", _NS):
        values: dict[int, str] = {}
        for i, c in enumerate(row.findall("m:c", _NS)):
            cells += 1
            if cells > MAX_CELLS:
                raise CollectError("SOURCE_TOO_LARGE")
            match = _REF.fullmatch(c.get("r") or "")
            col = _col(match.group(1)) if match else i
            kind = c.get("t")
            if kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
            else:
                v = c.find("m:v", _NS)
                text = "" if v is None or v.text is None else v.text
                if kind == "s":
                    try:
                        text = shared[int(text)]
                    except (ValueError, IndexError):
                        raise CollectError("SOURCE_FORMAT") from None
            values[col] = text
        width = max(values, default=-1) + 1
        rows.append([values.get(i, "") for i in range(width)])
    return rows
