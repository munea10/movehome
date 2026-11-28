"""관리자 인증(NFR-007). 익명 사용자 세션과 분리된 서버 세션(PostgreSQL)으로 관리한다.

- 계정: CLI(create-admin)로만 만든다. 비밀번호는 scrypt 해시만 저장한다. 기본 계정·기본 비밀번호·하드코딩된 키는 없다.
- 비활성 조건: ADMIN_ENABLED가 false이거나 DB가 없거나 활성 계정이 없으면 /api/admin 전체가 403(로그인도 불가).
- 세션: 무작위 256비트 토큰을 HttpOnly·SameSite=Strict·Path=/api/admin 쿠키로 준다. DB에는 SHA-256 해시만.
  미사용 30분·최대 8시간(설정) 뒤 만료, 로그아웃 시 즉시 폐기. 다시 로그인하면 그 계정의 이전 세션을 폐기한다.
- CSRF: 로그인 응답으로 준 CSRF 토큰(해시만 저장)을 상태 변경 요청 머리글 X-MoveHome-Admin-CSRF로 받아 대조한다.
  출처(Origin) 확인(RequestMiddleware)과 SameSite=Strict 쿠키를 함께 쓴다.
- 실패 제한: 계정별 연속 실패 5회면 15분 잠금(잠긴 동안은 비밀번호가 맞아도 거절, 응답은 실패와 같음).
  모든 아이디를 합쳐 10분 동안 실패가 한도를 넘으면 잠시 모든 로그인을 429로 거절한다(없는 아이디 대입 포함). 아이디·IP는 저장하지 않는다.
- 없는 아이디·잠긴 계정도 같은 비용의 해시 확인을 해 응답 시간으로 구분하기 어렵게 한다.
- 아이디·비밀번호·토큰은 로그·응답·오류에 남기지 않는다.
"""
import hashlib
import hmac
import logging
import secrets
import threading
from dataclasses import dataclass

import psycopg

from app.security import hash_password, verify_password

logger = logging.getLogger("movehome.admin")

COOKIE = "mh_admin"
CSRF_HEADER = "X-MoveHome-Admin-CSRF"
COOKIE_PATH = "/api/admin"
GLOBAL_WINDOW_MINUTES = 10
MAX_FIELD = 100

_dummy_lock = threading.Lock()
_dummy_hash: str | None = None


def _dummy() -> str:
    """없는 아이디에도 같은 비용의 확인을 하기 위한 해시(무작위 비밀번호, 프로세스마다 새로 만듦)."""
    global _dummy_hash
    with _dummy_lock:
        if _dummy_hash is None:
            _dummy_hash = hash_password(secrets.token_urlsafe(24))
        return _dummy_hash


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class LoginFailed(Exception):
    """아이디·비밀번호 오류, 잠긴 계정, 비활성 계정(구분하지 않는다)."""


class LoginThrottled(Exception):
    """전체 로그인 실패가 한도를 넘었다."""


@dataclass(frozen=True)
class Login:
    token: str
    csrf: str
    expires_at: object
    max_age: int


@dataclass(frozen=True)
class AdminSession:
    id: int
    account_id: int
    username: str
    csrf_hash: str
    expires_at: object


class AdminAuth:
    def __init__(self, settings, db):
        self._s = settings
        self._db = db

    def available(self) -> bool:
        """관리자 기능을 쓸 수 있는지(설정·DB·활성 계정)."""
        if not self._s.admin_enabled or not self._db.configured:
            return False
        try:
            with self._db.connection() as conn:
                return conn.execute("SELECT 1 FROM admin_accounts WHERE is_active LIMIT 1").fetchone() is not None
        except Exception:  # noqa: BLE001 - DB가 없으면 비활성으로 본다
            return False

    # ── 로그인 ──────────────────────────────────────────
    def login(self, username: str, password: str) -> Login:
        if not (0 < len(username) <= MAX_FIELD and 0 < len(password) <= MAX_FIELD):
            raise LoginFailed()
        with self._db.connection() as conn:
            failures = conn.execute(
                "SELECT coalesce(sum(failures), 0) AS n FROM admin_login_failures WHERE bucket > now() - make_interval(mins => %s)",
                (GLOBAL_WINDOW_MINUTES,),
            ).fetchone()["n"]
            if failures >= self._s.admin_global_failure_limit:
                logger.warning("admin_login_throttled")
                raise LoginThrottled()
            account = conn.execute(
                """SELECT id, password_hash, is_active, failed_attempts, locked_until IS NOT NULL AND locked_until > now() AS locked
                   FROM admin_accounts WHERE username = %s""",
                (username,),
            ).fetchone()
        usable = account is not None and account["is_active"] and not account["locked"]
        # 판정과 상관없이 해시 확인을 한 번 한다(응답 시간으로 아이디 존재·잠김을 구분하기 어렵게).
        ok = verify_password(password, account["password_hash"] if usable else _dummy()) and usable
        if not ok:
            # 실패 기록을 먼저 확정한다(같은 트랜잭션에서 예외를 던지면 기록이 되돌려져 잠금·전체 한도가 작동하지 않는다).
            with self._db.connection() as conn, conn.transaction():
                self._record_failure(conn, account["id"] if account is not None and account["is_active"] else None)
            logger.warning("admin_login_failed")
            raise LoginFailed()
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE admin_accounts SET failed_attempts = 0, locked_until = NULL, last_login_at = now(), updated_at = now() WHERE id = %s",
                (account["id"],),
            )
            # 같은 계정의 이전 세션은 폐기한다(세션 고정·잔여 세션 방지).
            conn.execute("UPDATE admin_sessions SET revoked_at = now() WHERE account_id = %s AND revoked_at IS NULL", (account["id"],))
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            max_age = self._s.admin_session_max_hours * 3600
            row = conn.execute(
                """INSERT INTO admin_sessions (token_hash, csrf_hash, account_id, expires_at)
                   VALUES (%s, %s, %s, now() + make_interval(secs => %s)) RETURNING expires_at""",
                (_digest(token), _digest(csrf), account["id"], max_age),
            ).fetchone()
        logger.info("admin_login_succeeded")
        return Login(token, csrf, row["expires_at"], max_age)

    def _record_failure(self, conn: psycopg.Connection, account_id: int | None) -> None:
        conn.execute(
            """INSERT INTO admin_login_failures (bucket, failures) VALUES (date_trunc('minute', now()), 1)
               ON CONFLICT (bucket) DO UPDATE SET failures = admin_login_failures.failures + 1"""
        )
        conn.execute("DELETE FROM admin_login_failures WHERE bucket < now() - interval '1 day'")
        if account_id is not None:
            conn.execute(
                """UPDATE admin_accounts SET failed_attempts = failed_attempts + 1, updated_at = now(),
                       locked_until = CASE WHEN failed_attempts + 1 >= %s THEN now() + make_interval(mins => %s) ELSE locked_until END
                   WHERE id = %s""",
                (self._s.admin_max_failed_attempts, self._s.admin_lock_minutes, account_id),
            )

    # ── 세션 ───────────────────────────────────────────
    def resolve(self, token: str | None) -> AdminSession | None:
        """유효한 세션이면 마지막 사용 시각을 갱신해 돌려준다. 만료·폐기·비활성 계정이면 None."""
        if not token or len(token) > 200:
            return None
        try:
            digest = _digest(token)
        except UnicodeEncodeError:
            return None
        with self._db.connection() as conn:
            row = conn.execute(
                """UPDATE admin_sessions s SET last_seen_at = now()
                   FROM admin_accounts a
                   WHERE s.token_hash = %s AND a.id = s.account_id AND a.is_active AND s.revoked_at IS NULL
                     AND s.expires_at > now() AND s.last_seen_at > now() - make_interval(mins => %s)
                   RETURNING s.id, s.account_id, a.username, s.csrf_hash, s.expires_at""",
                (digest, self._s.admin_session_idle_minutes),
            ).fetchone()
        return None if row is None else AdminSession(row["id"], row["account_id"], row["username"], row["csrf_hash"], row["expires_at"])

    @staticmethod
    def csrf_ok(session: AdminSession, header: str | None) -> bool:
        if not header or len(header) > 200:
            return False
        try:
            return hmac.compare_digest(_digest(header), session.csrf_hash)
        except UnicodeEncodeError:
            return False

    def logout(self, session: AdminSession) -> None:
        with self._db.connection() as conn:
            conn.execute("UPDATE admin_sessions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", (session.id,))
        logger.info("admin_logout")
