"""pytest 실행 중 DB 비밀번호 비노출(conftest가 연결한다). 실제 비밀번호는 바꾸지 않는다.

방침: 모든 출력 옵션을 안전하게 지원하려 하지 않는다. 실제 비밀값이 설정된 실행에서는 가림을 보장할 수 없는 옵션(-s, tee-sys,
실시간 로그, 로그 파일, --pdb, --trace, --showlocals, --debug)을 conftest가 사용 오류로 막고, 기본 캡처 경로만 지원한다.

1. 근원 제거: 테스트 DB 접속 설정을 libpq 해석 결과(conninfo_to_dict) 기준으로 검사하고, 비밀번호(URL userinfo·쿼리 password·PGPASSWORD)를
   빼서 실행별 임시 libpq 비밀번호 파일(PGPASSFILE)로만 넘긴다. 시험이 다루는 접속 문자열·환경변수·하위 프로세스에는 비밀번호가 없다.
   중복·모순·지원하지 않는 접속 옵션은 연결 전에 거부한다(값은 출력하지 않음).
2. 알려진 비밀값 제거: 등록된 비밀값과 변형(URL 인코딩·repr·JSON 이스케이프, 3단계까지 중첩)을 '***'로 바꾼다.
3. 형태 기반 제거: URL('scheme://user:비밀번호@'), 키=값(password=…), 딕셔너리('password': '…', 중첩 repr의 \\'password\\' 포함).
적용 경로(기본 캡처): 로그 레코드(메시지·예외·extra 필드), 실패 보고서·캡처 구역(-rA·JUnit XML 포함).
한계: pytest 밖 스크립트, 파일 디스크립터 직접 출력, 비밀값을 일부러 변형해 출력하는 신뢰할 수 없는 시험 코드는 보호하지 않는다.
"""
import atexit
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit

MASK = "***"
_known: set[str] = set()
_variants: list[str] = []

_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/@\s'\"]+:)((?:[^@\s'\"\\]|\\.)*)@")
_KV = re.compile(r"""(?i)\b((?:pg)?pass(?:word|wd)?\s*=\s*)('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|[^\s'"&]+)""")
# 딕셔너리 표기. 키·값의 따옴표 앞에 역슬래시가 붙는 중첩 repr도 처리한다. 값은 같은 (역슬래시+)따옴표가 다시 나오고
# 그 뒤가 쉼표·닫는 괄호·줄 끝일 때 끝난다(값 안의 이스케이프된 따옴표에서 일찍 끊기지 않게).
_DICT = re.compile(r"""(?i)((\\*)['"](?:pg)?pass(?:word|wd)?\2['"]\s*:\s*)(\\*)(['"])(.*?)\3\4(?=\s*(?:[,}\])]|\\*['"]|$))""", re.S)


def _escapes(text: str) -> set[str]:
    one = {text, json.dumps(text)[1:-1], repr(text)[1:-1], text.replace("\\", "\\\\"), text.replace("'", "\\'"), text.replace('"', '\\"'),
           quote(text, safe=""), quote(text), quote_plus(text)}
    return {e for e in one if e}


def register(secret: str | None) -> None:
    """출력에서 지울 알려진 비밀값. 6자 미만은 일반 문자열과 겹칠 수 있어 패턴 규칙에만 맡긴다."""
    global _variants
    if not secret or len(secret) < 6 or secret in _known:
        return
    _known.add(secret)
    found = {secret}
    layer = {secret}
    for _ in range(3):  # repr 안의 repr, URL 이중 인코딩 등 3단계 중첩 변형
        layer = {e for value in layer for e in _escapes(value)} - found
        found |= layer
    _variants = sorted(set(_variants) | {v for v in found if len(v) >= 6}, key=len, reverse=True)


def active() -> bool:
    return bool(_variants)


def redact(text: str) -> str:
    if not text:
        return text
    for value in _variants:
        if value in text:
            text = text.replace(value, MASK)
    text = _URL.sub(lambda m: m.group(1) + (m.group(2) if m.group(2) in ("", MASK) else MASK) + "@", text)
    text = _DICT.sub(lambda m: m.group(1) + m.group(3) + m.group(4) + (m.group(5) if m.group(5) == MASK else MASK) + m.group(3) + m.group(4), text)
    return _KV.sub(lambda m: m.group(1) + (m.group(2)[0] + MASK + m.group(2)[0] if m.group(2)[:1] in ("'", '"') else MASK), text)


# ── 1. 근원 제거: libpq 해석 기준 접속 설정 검사 ─────────────────────────

class UnsupportedDsn(ValueError):
    """지원하지 않는 접속 설정. 메시지에는 옵션 이름만 쓰고 값은 쓰지 않는다."""


ALLOWED_KEYS = {"host", "port", "dbname", "user", "password", "connect_timeout", "application_name", "sslmode"}
QUERY_KEYS = {"password", "connect_timeout", "application_name", "sslmode"}


def dsn_password(url: str | None) -> str | None:
    """libpq가 해석한 비밀번호(등록용). 해석할 수 없으면 None."""
    if not url:
        return None
    try:
        from psycopg.conninfo import conninfo_to_dict
        return conninfo_to_dict(url).get("password") or None
    except Exception:  # noqa: BLE001 - 값이 섞일 수 있는 오류 원문은 쓰지 않는다
        return None


def parse_dsn(url: str) -> dict:
    """libpq 해석 결과(dict). URL 형식만, 단일 호스트만, 허용한 옵션만. 중복·모순은 거부."""
    from psycopg.conninfo import conninfo_to_dict
    if not re.match(r"(?i)^postgres(?:ql)?://", url or ""):
        raise UnsupportedDsn("postgresql:// URL 형식만 지원합니다(키=값 형식·서비스 이름 미지원)")
    try:
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
        params = conninfo_to_dict(url)
        base = conninfo_to_dict(url.split("?", 1)[0])  # 쿼리를 뺀 userinfo·호스트·경로만의 해석
    except Exception:  # noqa: BLE001
        raise UnsupportedDsn("접속 문자열을 해석하지 못했습니다") from None
    names = [k for k, _ in query]
    if len(names) != len(set(names)):
        raise UnsupportedDsn("같은 접속 옵션이 두 번 이상 지정됐습니다")
    if set(names) - QUERY_KEYS:
        raise UnsupportedDsn(f"지원하지 않는 쿼리 옵션: {', '.join(sorted(set(names) - QUERY_KEYS))}")
    if "password" in names and base.get("password") is not None:
        raise UnsupportedDsn("비밀번호가 사용자 정보와 쿼리 옵션 양쪽에 지정됐습니다")
    if set(params) - ALLOWED_KEYS:
        raise UnsupportedDsn(f"지원하지 않는 접속 옵션: {', '.join(sorted(set(params) - ALLOWED_KEYS))}")
    for key in ("host", "port"):
        if "," in str(params.get(key, "")):
            raise UnsupportedDsn("여러 호스트·포트 지정은 지원하지 않습니다")
    if not params.get("host") or not params.get("user") or not params.get("dbname"):
        raise UnsupportedDsn("호스트·계정·DB 이름을 URL에 모두 적어야 합니다")
    return params


def clean_url(params: dict) -> str:
    """비밀번호를 뺀 URL."""
    host = params["host"]
    host = f"[{host}]" if ":" in host else host
    port = f":{params['port']}" if params.get("port") else ""
    rest = {k: v for k, v in params.items() if k in QUERY_KEYS - {"password"}}
    query = f"?{urlencode(rest)}" if rest else ""
    return f"postgresql://{quote(params['user'], safe='')}@{host}{port}/{quote(params['dbname'], safe='')}{query}"


def strip_password(url: str, passfile_dir: Path, pgpassword: str | None = None) -> tuple[str, str | None]:
    """(비밀번호를 뺀 접속 문자열, PGPASSFILE 경로). URL·쿼리에 비밀번호가 없으면 PGPASSWORD 값을 쓴다."""
    params = parse_dsn(url)
    password = params.pop("password", None)
    if password is not None and pgpassword is not None and password != pgpassword:
        raise UnsupportedDsn("접속 문자열과 PGPASSWORD의 비밀번호가 서로 다릅니다")
    password = password if password is not None else pgpassword
    register(password)
    clean = clean_url(params)
    if password is None:
        return clean, None
    host, port, user = params["host"], str(params.get("port") or 5432), params["user"]

    def esc(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:")

    hosts = [host, "127.0.0.1", "localhost"] if host in ("127.0.0.1", "localhost") else [host]
    path = Path(passfile_dir) / "pgpass.conf"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(f"{esc(h)}:{port}:*:{esc(user)}:{esc(password)}" for h in dict.fromkeys(hosts)) + "\n")
    return clean, str(path)


# ── PGPASSFILE 임시 경로 ─────────────────────────────────

PASSFILE_ROOT = "movehome-pgpass"


def _pid_alive(pid: int) -> bool:
    """실행 중이면 True. 확인할 수 없으면 안전하게 True(지우지 않음)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.GetLastError() != 87  # 87: 없는 프로세스, 그 밖(권한 없음 등)은 살아 있다고 본다
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def sweep_stale(root: Path) -> int:
    """이전 실행이 강제 종료로 남긴 run-<pid>-* 폴더 중 그 프로세스가 끝난 것만 지운다(실행 중인 다른 시험의 파일은 그대로)."""
    removed = 0
    for child in root.glob("run-*-*") if root.is_dir() else []:
        match = re.fullmatch(r"run-(\d+)-[A-Za-z0-9_]+", child.name)
        if not match or int(match.group(1)) == os.getpid() or _pid_alive(int(match.group(1))):
            continue
        shutil.rmtree(child, ignore_errors=True)
        removed += 1
    return removed


def make_passfile_dir(root: Path | None = None) -> Path:
    """실행별 전용 폴더(<임시 폴더>/movehome-pgpass/run-<pid>-<임의>). 사용자 임시 폴더 아래라 Windows에서는 그 ACL(본인·SYSTEM·
    Administrators)을 물려받고, POSIX에서는 0700. 끝나면 conftest와 atexit가 지운다."""
    root = Path(root) if root else Path(tempfile.gettempdir()) / PASSFILE_ROOT
    root.mkdir(mode=0o700, exist_ok=True)
    sweep_stale(root)
    # Windows의 mkdtemp는 쓰기 가능 검사와 실제 권한이 다르면 PermissionError에도 반복한다.
    path = root / f"run-{os.getpid()}-{secrets.token_hex(8)}"
    path.mkdir(mode=0o700)
    atexit.register(shutil.rmtree, path, True)
    return path


# ── 2·3. 출력 경로(기본 캡처) ──────────────────────────────

_original_factory = logging.getLogRecordFactory()
_STANDARD = set(vars(logging.LogRecord("n", 0, "p", 0, "m", None, None))) | {"message", "asctime"}


def _redact_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - 형식이 잘못된 로그는 원래 동작에 맡긴다
        return
    clean = redact(message)
    if clean != message:
        record.msg, record.args = clean, None
    if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
        record.exc_text = logging.Formatter().formatException(record.exc_info)
    if record.exc_text:
        record.exc_text = redact(record.exc_text)  # 처리기는 exc_text가 있으면 다시 만들지 않는다
    if record.stack_info:
        record.stack_info = redact(record.stack_info)
    for key, value in list(vars(record).items()):  # extra 필드: 문자열 표시값으로 가린다
        if key in _STANDARD or value is None or isinstance(value, (int, float, bool)):
            continue
        text = value if isinstance(value, str) else repr(value)
        clean = redact(text)
        if clean != text:
            setattr(record, key, clean)


def _record_factory(*args, **kwargs):
    record = _original_factory(*args, **kwargs)
    _redact_record(record)
    return record


class RedactFilter(logging.Filter):
    """처리기에 붙인다. extra 필드는 레코드 생성 뒤에 붙으므로 여기서 최종 확인한다."""

    def filter(self, record: logging.LogRecord) -> bool:
        _redact_record(record)
        return True


def install_logging() -> None:
    logging.setLogRecordFactory(_record_factory)


def uninstall_logging() -> None:
    logging.setLogRecordFactory(_original_factory)
