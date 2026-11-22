"""RDB Repository(COMP-13). 모든 SQL은 매개변수 바인딩(%s)만 쓰고 문자열로 값을 이어 붙이지 않는다(SQL Injection 방어).

이번 단계는 기반 구조와 읽기·쓰기 검증용 저장소만 둔다. 혜택·전월세·역·학교·배출정보 조회 저장소는 기능별 실제 연동 단계에서 추가한다.
"""
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors


class JobConflict(Exception):
    """같은 데이터 종류의 작업이 이미 대기·실행 중"""


@dataclass(frozen=True)
class District:
    code: str
    name: str


class DistrictRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def list(self) -> list[District]:
        rows = self.conn.execute("SELECT code, name FROM districts ORDER BY code").fetchall()
        return [District(r["code"], r["name"]) for r in rows]

    def code_for(self, name: str) -> str | None:
        row = self.conn.execute("SELECT code FROM districts WHERE name = %s", (name,)).fetchone()
        return row["code"] if row else None


class FeedbackRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def save(self, message_id: str, helpful: bool) -> bool:
        """처음 받은 피드백만 저장한다. 이미 있으면 False(중복·변경 정책은 계약 합의 전)."""
        row = self.conn.execute(
            "INSERT INTO answer_feedback (message_id, helpful) VALUES (%s, %s) ON CONFLICT (message_id) DO NOTHING RETURNING id",
            (message_id, helpful),
        ).fetchone()
        return row is not None

    def get(self, message_id: str) -> bool | None:
        row = self.conn.execute("SELECT helpful FROM answer_feedback WHERE message_id = %s", (message_id,)).fetchone()
        return None if row is None else row["helpful"]


class CollectionJobRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def create(self, dataset: str, trigger: str, requested_by: int | None = None) -> dict:
        try:
            with self.conn.transaction():
                return self.conn.execute(
                    "INSERT INTO collection_jobs (dataset, status, trigger, requested_by) VALUES (%s, 'queued', %s, %s) RETURNING *",
                    (dataset, trigger, requested_by),
                ).fetchone()
        except pg_errors.UniqueViolation as exc:
            raise JobConflict(dataset) from exc

    def mark_running(self, job_id: UUID) -> dict | None:
        return self.conn.execute(
            "UPDATE collection_jobs SET status = 'running', started_at = now() WHERE id = %s AND status = 'queued' RETURNING *",
            (job_id,),
        ).fetchone()

    def mark_succeeded(self, job_id: UUID, processed_count: int, base_date: date | None) -> dict | None:
        return self.conn.execute(
            """UPDATE collection_jobs SET status = 'succeeded', finished_at = now(), processed_count = %s, base_date = %s
               WHERE id = %s AND status = 'running' RETURNING *""",
            (processed_count, base_date, job_id),
        ).fetchone()

    def mark_failed(self, job_id: UUID, failure_code: str, kept_existing_data: bool) -> dict | None:
        return self.conn.execute(
            """UPDATE collection_jobs SET status = 'failed', finished_at = now(), failure_code = %s, kept_existing_data = %s
               WHERE id = %s AND status IN ('queued', 'running') RETURNING *""",
            (failure_code, kept_existing_data, job_id),
        ).fetchone()

    def get(self, job_id: UUID) -> dict | None:
        return self.conn.execute("SELECT * FROM collection_jobs WHERE id = %s", (job_id,)).fetchone()

    def latest_per_dataset(self) -> list[dict]:
        return self.conn.execute(
            "SELECT DISTINCT ON (dataset) * FROM collection_jobs ORDER BY dataset, created_at DESC"
        ).fetchall()


class AdminAccountRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def create(self, username: str, password_hash: str) -> int:
        row = self.conn.execute(
            "INSERT INTO admin_accounts (username, password_hash) VALUES (%s, %s) RETURNING id",
            (username, password_hash),
        ).fetchone()
        return row["id"]

    def get_by_username(self, username: str) -> dict | None:
        return self.conn.execute(
            "SELECT id, username, password_hash, is_active, failed_attempts, locked_until FROM admin_accounts WHERE username = %s",
            (username,),
        ).fetchone()
