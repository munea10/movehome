"""순서가 있는 SQL 마이그레이션 실행기.

- migrations/NNNN_이름.sql을 번호 순서대로 한 번씩 적용하고 schema_migrations에 버전·체크섬을 기록한다.
- 이미 적용한 파일은 다시 실행하지 않는다(재실행 안전). 적용한 파일의 내용이 바뀌면 중단한다(체크섬 불일치).
- 여러 프로세스가 동시에 실행해도 advisory lock으로 한 번만 적용한다.
- 데이터를 지우는 down 마이그레이션은 두지 않는다.

실행: python -m app.db.migrate  (DATABASE_URL 필요)
"""
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LOCK_ID = 7_201_126  # 임의의 고정 값(이 앱 전용 advisory lock)
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    items: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME.match(path.name)
        if not match:
            raise MigrationError(f"잘못된 마이그레이션 파일 이름: {path.name}")
        items.append(Migration(match.group(1), path.stem, path.read_text(encoding="utf-8")))
    versions = [m.version for m in items]
    if len(versions) != len(set(versions)):
        raise MigrationError("마이그레이션 번호가 중복됩니다.")
    return items


def migrate(conn: psycopg.Connection, migrations: list[Migration] | None = None) -> list[str]:
    """적용하지 않은 마이그레이션을 적용하고 적용한 버전 목록을 돌려준다."""
    if not conn.autocommit:
        raise MigrationError("마이그레이션은 autocommit 연결에서 실행해야 합니다(파일마다 별도 트랜잭션).")
    migrations = load_migrations() if migrations is None else migrations
    applied_now: list[str] = []
    conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_ID,))
    try:
        with conn.transaction():
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    text PRIMARY KEY,
                    name       text NOT NULL,
                    checksum   text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        with conn.cursor(row_factory=tuple_row) as cur:
            applied = dict(cur.execute("SELECT version, checksum FROM schema_migrations").fetchall())
        for migration in migrations:
            if migration.version in applied:
                if applied[migration.version] != migration.checksum:
                    raise MigrationError(f"이미 적용한 마이그레이션 {migration.name}의 내용이 바뀌었습니다. 새 번호로 추가해 주세요.")
                continue
            with conn.transaction():
                conn.execute(migration.sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                    (migration.version, migration.name, migration.checksum),
                )
            applied_now.append(migration.version)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
    return applied_now


def main() -> int:
    from app.config import get_settings

    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True, connect_timeout=settings.db_connect_timeout_s) as conn:
            applied = migrate(conn)
    except psycopg.OperationalError:
        # 연결 문자열(비밀번호)을 출력하지 않는다.
        print("PostgreSQL에 연결하지 못했습니다. DATABASE_URL과 DB 실행 상태를 확인해 주세요.", file=sys.stderr)
        return 1
    except MigrationError as exc:
        print(f"마이그레이션 중단: {exc}", file=sys.stderr)
        return 1
    print(f"적용한 마이그레이션: {', '.join(applied) if applied else '없음(최신 상태)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def schema_status(conn: psycopg.Connection, migrations: list[Migration] | None = None) -> dict:
    """적용 상태(읽기만). status: ok | outdated(적용 안 된 파일 있음) | missing(마이그레이션 기록 없음) | mismatch(적용한 파일 내용이 바뀜)."""
    migrations = load_migrations() if migrations is None else migrations
    expected = migrations[-1].version if migrations else None
    cur = conn.cursor(row_factory=tuple_row)
    exists = cur.execute("SELECT to_regclass('schema_migrations')").fetchone()[0]
    if not exists:
        return {"status": "missing", "applied": None, "expected": expected}
    applied = dict(cur.execute("SELECT version, checksum FROM schema_migrations").fetchall())
    latest = max(applied) if applied else None
    if any(applied.get(m.version) not in (None, m.checksum) for m in migrations):
        return {"status": "mismatch", "applied": latest, "expected": expected}
    pending = [m.version for m in migrations if m.version not in applied]
    return {"status": "outdated" if pending else "ok", "applied": latest, "expected": expected, "pending": pending}
