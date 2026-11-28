"""공식 공개 파일 내려받기·보관·읽기(DATA-03·04). 인증키가 필요 없는 공개 파일만 다룬다.

- 공공데이터포털 파일데이터: 포털 화면과 같은 공식 경로(/tcs/dss/selectFileDataDownload.do → /cmm/cmm/fileDownload.do)만 쓴다.
- 표준데이터처럼 제공기관 사이트에서 내려받는 파일은 제공기관이 공개한 다운로드 주소만 쓴다.
- 접근이 막히면(403·로그인·자동등록 방지 문자) 우회하지 않고 SOURCE_ACCESS_DENIED로 멈춘다.
- 받은 파일은 저장소 밖 보관 경로(data/raw, Git 제외)에 그대로 저장하고 manifest.json에 주소·파일명·해시·크기·기준일·시각을 남긴다.
"""
import csv
import hashlib
import io
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from email.message import Message
from pathlib import Path

from . import CollectError

PORTAL = "https://www.data.go.kr"
MAX_FILE = 50 * 1024 * 1024
USER_AGENT = "MoveHome-DataCollector/1.0 (public file download)"
RAW_ROOT = Path(__file__).resolve().parents[3] / "data" / "raw"
_FILE_DATE = re.compile(r"_(\d{8})\.[A-Za-z0-9]+$")


@dataclass(frozen=True)
class SourceFile:
    """수집에 쓰는 원천 파일 1개와 그 출처 기록."""
    source_id: str
    download_url: str
    file_name: str
    sha256: str
    size_bytes: int
    downloaded_at: datetime
    source_base_date: date | None
    path: str | None = None

    def to_json(self) -> dict:
        data = asdict(self)
        data["downloaded_at"] = self.downloaded_at.isoformat()
        data["source_base_date"] = self.source_base_date.isoformat() if self.source_base_date else None
        return data

    @classmethod
    def from_json(cls, data: dict) -> "SourceFile":
        return cls(
            source_id=data["source_id"], download_url=data["download_url"], file_name=data["file_name"], sha256=data["sha256"],
            size_bytes=int(data["size_bytes"]), downloaded_at=datetime.fromisoformat(data["downloaded_at"]),
            source_base_date=date.fromisoformat(data["source_base_date"]) if data.get("source_base_date") else None,
            path=data.get("path"),
        )


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def base_date_from_name(file_name: str) -> date | None:
    """공식 파일명 끝의 _YYYYMMDD(포털이 붙이는 데이터 기준일). 없거나 날짜가 아니면 None."""
    match = _FILE_DATE.search(unicodedata.normalize("NFC", file_name))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def describe_local(path: Path, source_id: str, download_url: str, downloaded_at: datetime, base_date: date | None = None) -> tuple[SourceFile, bytes]:
    """이미 내려받은 공식 파일(수동 다운로드 포함)의 기록을 만든다."""
    content = path.read_bytes()
    if not content:
        raise CollectError("SOURCE_EMPTY")
    if len(content) > MAX_FILE:
        raise CollectError("SOURCE_TOO_LARGE")
    if not re.match(r"^https?://", download_url):
        raise CollectError("SOURCE_URL_INVALID")
    meta = SourceFile(
        source_id=source_id, download_url=download_url, file_name=path.name, sha256=sha256(content), size_bytes=len(content),
        downloaded_at=downloaded_at, source_base_date=base_date or base_date_from_name(path.name), path=str(path),
    )
    return meta, content


# ── 읽기 ────────────────────────────────────────────────────────────────────────────────────

def decode_text(content: bytes) -> tuple[str, str]:
    """UTF-8(BOM 포함) 또는 CP949(EUC-KR 확장)로 엄격하게 해석한다. 둘 다 아니면 SOURCE_ENCODING.

    UTF-8로 먼저 시도한다. CP949 바이트열이 우연히 UTF-8로 해석되는 경우는 한글 문서에서 사실상 없다.
    """
    if not content:
        raise CollectError("SOURCE_EMPTY")
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "�" in text or "\x00" in text:
            raise CollectError("SOURCE_ENCODING")
        return unicodedata.normalize("NFC", text), "utf-8" if encoding == "utf-8-sig" else "cp949"
    raise CollectError("SOURCE_ENCODING")


def read_csv(content: bytes, required: tuple[str, ...]) -> tuple[list[str], list[list[str]], str]:
    """(헤더, 데이터 행, 인코딩). 필수 헤더가 없거나 중복되면 SOURCE_FORMAT. 빈 줄은 건너뛴다."""
    text, encoding = decode_text(content)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error:
        raise CollectError("SOURCE_FORMAT") from None
    rows = [r for r in rows if any(cell.strip() for cell in r)]
    if not rows:
        raise CollectError("SOURCE_EMPTY")
    header = [h.strip() for h in rows[0]]
    if len(set(header)) != len(header) or any(name not in header for name in required):
        raise CollectError("SOURCE_FORMAT", {"missing_headers": sum(name not in header for name in required)})
    return header, rows[1:], encoding


def missing_headers(content: bytes, required: tuple[str, ...]) -> list[str]:
    """진단용: 필수 헤더 중 없는 이름(헤더 이름만 돌려주며 데이터 값은 담지 않는다)."""
    text, _ = decode_text(content)
    first = next(csv.reader(io.StringIO(text, newline="")), [])
    header = {h.strip() for h in first}
    return [name for name in required if name not in header]


# ── 내려받기 ─────────────────────────────────────────────────────────────────────────────────

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 다른 주소(로그인·오류 화면)로 넘어가면 따라가지 않고 실패로 본다.


Opener = Callable[[urllib.request.Request, float], "urllib.response.addinfourl"]


def _default_open(request: urllib.request.Request, timeout: float):
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


def _fetch(url: str, *, data: bytes | None = None, referer: str | None = None, opener: Opener = _default_open,
           timeout: float = 30) -> tuple[bytes, Message]:
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with opener(request, timeout) as response:
            body = response.read(MAX_FILE + 1)
            if len(body) > MAX_FILE:
                raise CollectError("SOURCE_TOO_LARGE")
            return body, response.headers
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308, 401, 403):
            raise CollectError("SOURCE_ACCESS_DENIED") from None
        raise CollectError("SOURCE_UNAVAILABLE") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise CollectError("SOURCE_UNAVAILABLE") from None


def _attachment_name(headers: Message) -> str | None:
    disposition = headers.get("Content-Disposition") or ""
    if "attachment" not in disposition.lower():
        return None
    star = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", disposition, re.I)
    if star:
        return urllib.parse.unquote(star.group(1).strip().strip('"'))
    plain = re.search(r'filename="?([^";]+)"?', disposition, re.I)
    if not plain:
        return None
    raw = plain.group(1)
    try:  # HTTP 헤더는 latin-1로 들어오지만 포털은 UTF-8 바이트를 그대로 보낸다.
        return raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw


def _safe_name(name: str) -> str:
    name = unicodedata.normalize("NFC", name).replace("/", "_").replace("\\", "_").strip()
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    if not name or name in (".", ".."):
        raise CollectError("SOURCE_FORMAT")
    return name[:150]


def download_portal_file(source_id: str, public_data_pk: str, detail_pk: str, *, opener: Opener = _default_open,
                         now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> tuple[SourceFile, bytes]:
    """공공데이터포털 파일데이터 1개(포털 '다운로드' 버튼과 같은 두 단계 요청)."""
    page = f"{PORTAL}/data/{public_data_pk}/fileData.do"
    form = urllib.parse.urlencode({
        "publicDataDetailPk": detail_pk, "publicDataPk": public_data_pk, "atchFileId": "", "fileDetailSn": "1",
        "publicDataTyCode": "PR0051",
    }).encode()
    body, _ = _fetch(f"{PORTAL}/tcs/dss/selectFileDataDownload.do", data=form, referer=page, opener=opener)
    try:
        info = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CollectError("SOURCE_FORMAT") from None
    atch, sn = info.get("atchFileId"), info.get("fileDetailSn")
    if info.get("status") is not True or not atch or not re.fullmatch(r"FILE_\d{6,20}", str(atch)):
        raise CollectError("SOURCE_NOT_DIRECT")  # 제공기관 사이트에서만 받는 자료
    detail = info.get("dataSetFileDetailInfo") or {}
    query = urllib.parse.urlencode({"atchFileId": atch, "fileDetailSn": sn or 1, "dataNm": detail.get("dataNm") or ""})
    url = f"{PORTAL}/cmm/cmm/fileDownload.do?{query}"
    content, headers = _fetch(url, referer=page, opener=opener)
    name = _attachment_name(headers)
    if not content or name is None:
        raise CollectError("SOURCE_ACCESS_DENIED")  # 첨부가 아닌 화면(로그인·제한 안내)
    stdr = _portal_date(detail.get("stdrDe"))
    file_name = _safe_name(name)
    return SourceFile(source_id, url, file_name, sha256(content), len(content), now(), base_date_from_name(file_name) or stdr), content


def _portal_date(value: object) -> date | None:
    """포털 stdrDe(MM/DD/YYYY 또는 YYYY-MM-DD)."""
    text = str(value or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def download_url(source_id: str, url: str, *, referer: str | None = None, opener: Opener = _default_open,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> tuple[SourceFile, bytes]:
    """제공기관이 공개한 직접 다운로드 주소 1개."""
    content, headers = _fetch(url, referer=referer, opener=opener)
    name = _attachment_name(headers)
    if not content or name is None:
        raise CollectError("SOURCE_ACCESS_DENIED")
    file_name = _safe_name(name)
    return SourceFile(source_id, url, file_name, sha256(content), len(content), now(), base_date_from_name(file_name)), content


def save(dataset: str, files: list[tuple[SourceFile, bytes]], root: Path = RAW_ROOT) -> Path:
    """data/raw/<dataset>/<UTC 시각>/ 아래에 원천 파일과 manifest.json을 저장한다(덮어쓰지 않음)."""
    stamp = max(meta.downloaded_at for meta, _ in files).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = root / dataset / stamp
    target.mkdir(parents=True, exist_ok=False)
    records = []
    for meta, content in files:
        path = target / meta.file_name
        path.write_bytes(content)
        records.append({**meta.to_json(), "path": path.name})
    (target / "manifest.json").write_text(json.dumps({"dataset": dataset, "files": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_manifest(directory: Path) -> list[tuple[SourceFile, bytes]]:
    """저장한 원천 파일을 읽고 해시·크기가 기록과 같은지 확인한다(다르면 SOURCE_CHANGED)."""
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise CollectError("MANIFEST_INVALID") from None
    result = []
    for record in manifest.get("files", []):
        meta = SourceFile.from_json(record)
        path = directory / Path(record["path"]).name
        try:
            content = path.read_bytes()
        except OSError:
            raise CollectError("MANIFEST_INVALID") from None
        if sha256(content) != meta.sha256 or len(content) != meta.size_bytes:
            raise CollectError("SOURCE_CHANGED")
        result.append((SourceFile(**{**asdict(meta), "path": str(path)}), content))
    if not result:
        raise CollectError("MANIFEST_INVALID")
    return result


def latest_dir(dataset: str, root: Path = RAW_ROOT) -> Path | None:
    base = root / dataset
    dirs = sorted(p for p in base.iterdir() if (p / "manifest.json").exists()) if base.exists() else []
    return dirs[-1] if dirs else None
