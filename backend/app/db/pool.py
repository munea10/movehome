"""PostgreSQL 연결 풀. DB가 꺼져 있어도 앱은 시작하고, 요청 시점에 503(SERVICE_UNAVAILABLE)으로 응답한다."""
import logging
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger("movehome.db")


class DatabaseUnavailable(Exception):
    """DB 설정이 없거나 연결할 수 없음. 연결 문자열(비밀번호 포함)은 메시지에 넣지 않는다."""


class Database:
    def __init__(self, url: str | None, *, min_size: int = 1, max_size: int = 5, connect_timeout_s: int = 3, acquire_timeout_s: float = 3.0):
        self._url = url
        self._acquire_timeout_s = acquire_timeout_s
        self._pool: ConnectionPool | None = None
        if url:
            self._pool = ConnectionPool(
                url,
                min_size=min_size,
                max_size=max_size,
                open=False,
                kwargs={"connect_timeout": connect_timeout_s, "row_factory": dict_row, "application_name": "movehome-api"},
                name="movehome",
            )

    @property
    def configured(self) -> bool:
        return self._pool is not None

    def open(self) -> None:
        if self._pool is not None:
            # wait=False: DB가 아직 준비되지 않아도 앱 시작을 막지 않는다.
            self._pool.open(wait=False)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        if self._pool is None:
            raise DatabaseUnavailable("database not configured")
        try:
            with self._pool.connection(timeout=self._acquire_timeout_s) as conn:
                yield conn
        except PoolTimeout as exc:
            raise DatabaseUnavailable("database connection timeout") from exc
        except psycopg.OperationalError as exc:
            raise DatabaseUnavailable("database operational error") from exc

    def ping(self) -> bool:
        try:
            with self.connection() as conn:
                conn.execute("SELECT 1")
            return True
        except DatabaseUnavailable:
            return False
        except psycopg.Error as exc:
            logger.warning("db_ping_failed type=%s", type(exc).__name__)
            return False
