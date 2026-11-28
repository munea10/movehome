"""RDB Repository(COMP-13). 모든 SQL은 매개변수 바인딩(%s)만 쓰고 문자열로 값을 이어 붙이지 않는다(SQL Injection 방어).

혜택(DATA-01)과 데이터 출처 저장소까지 구현했다. 전월세·역·학교·배출정보 조회 저장소는 기능별 실제 연동 단계에서 추가한다.
"""
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb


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


@dataclass(frozen=True)
class BenefitRow:
    """적재할 혜택 1건. 원문에 없는 값은 빈 문자열 또는 None이다."""
    id: str
    title: str
    agency: str
    level: str
    district_code: str | None
    target: str
    summary: str
    content: str
    apply_method: str
    apply_period: str | None
    contact: str | None
    url: str
    age_groups: list[str]
    household_types: list[str]
    user_types: str | None
    base_date: date | None
    source_id: str


class BenefitRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def active_count(self, source_id: str) -> int:
        return self.conn.execute(
            "SELECT count(*) AS n FROM benefits WHERE source_id = %s AND withdrawn_at IS NULL", (source_id,)
        ).fetchone()["n"]

    def active_among(self, source_id: str, ids: list[str]) -> int:
        return self.conn.execute(
            "SELECT count(*) AS n FROM benefits WHERE source_id = %s AND withdrawn_at IS NULL AND id = ANY(%s)", (source_id, ids)
        ).fetchone()["n"]

    def upsert(self, row: BenefitRow) -> str:
        """'inserted' | 'updated' | 'unchanged' | 'conflict'(다른 출처가 쓰는 ID라 바꾸지 않음). 트랜잭션 안에서 호출한다."""
        found = self.conn.execute(
            """
            INSERT INTO benefits AS b (id, title, agency, level, district_code, target, summary, content, apply_method, apply_period,
                contact, url, age_groups, household_types, user_types, base_date, source_id)
            VALUES (%(id)s, %(title)s, %(agency)s, %(level)s, %(district_code)s, %(target)s, %(summary)s, %(content)s, %(apply_method)s,
                %(apply_period)s, %(contact)s, %(url)s, %(age_groups)s, %(household_types)s, %(user_types)s, %(base_date)s, %(source_id)s)
            ON CONFLICT (id) DO UPDATE SET
                title = EXCLUDED.title, agency = EXCLUDED.agency, level = EXCLUDED.level, district_code = EXCLUDED.district_code,
                target = EXCLUDED.target, summary = EXCLUDED.summary, content = EXCLUDED.content, apply_method = EXCLUDED.apply_method,
                apply_period = EXCLUDED.apply_period, contact = EXCLUDED.contact, url = EXCLUDED.url, age_groups = EXCLUDED.age_groups,
                household_types = EXCLUDED.household_types, user_types = EXCLUDED.user_types, base_date = EXCLUDED.base_date,
                collected_at = now(), withdrawn_at = NULL,
                updated_at = CASE WHEN b.withdrawn_at IS NOT NULL OR
                    (b.title, b.agency, b.level, b.district_code, b.target, b.summary, b.content, b.apply_method, b.apply_period, b.contact,
                     b.url, b.age_groups, b.household_types, b.user_types, b.base_date)
                    IS DISTINCT FROM
                    (EXCLUDED.title, EXCLUDED.agency, EXCLUDED.level, EXCLUDED.district_code, EXCLUDED.target, EXCLUDED.summary,
                     EXCLUDED.content, EXCLUDED.apply_method, EXCLUDED.apply_period, EXCLUDED.contact, EXCLUDED.url, EXCLUDED.age_groups,
                     EXCLUDED.household_types, EXCLUDED.user_types, EXCLUDED.base_date)
                    THEN now() ELSE b.updated_at END
            WHERE b.source_id = EXCLUDED.source_id
            RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed
            """,
            vars(row),
        ).fetchone()
        if found is None:
            return "conflict"
        return "inserted" if found["inserted"] else "updated" if found["changed"] else "unchanged"

    def withdraw_missing(self, source_id: str, seen_ids: list[str]) -> int:
        return self.conn.execute(
            "UPDATE benefits SET withdrawn_at = now() WHERE source_id = %s AND withdrawn_at IS NULL AND id <> ALL(%s)",
            (source_id, seen_ids),
        ).rowcount

    def search(self, district: str, age_groups: list[str], household_type: str) -> list[dict]:
        """구·군과 부산시 전체 혜택 중 조건과 어긋나지 않는 후보. 연령·가구가 비어 있으면(제한 없음·미확인) 제외하지 않는다.

        사용자구분이 사업자·법인·시설·단체뿐인 서비스는 전입 개인 대상 목록에서 뺀다(저장은 하고 상세 조회는 가능, 모르는 값이면 빼지 않음).
        다만 지원대상 원문이 주민등록·거주를 요구하면 주민이 신청하는 서비스이므로 남긴다(예: 청년 창업자 임차료 지원).
        """
        return self.conn.execute(
            """
            SELECT b.id, b.title, b.agency, b.level, b.target, b.summary, b.apply_method, b.apply_period, b.age_groups,
                   b.url, b.base_date
            FROM benefits b LEFT JOIN districts d ON d.code = b.district_code
            WHERE b.withdrawn_at IS NULL
              AND (b.level = 'city' OR d.name = %(district)s)
              AND (b.age_groups = '{}' OR b.age_groups && %(ages)s::text[])
              AND (b.household_types = '{}' OR %(household)s = ANY (b.household_types))
              AND (b.user_types IS NULL OR b.user_types ~ '개인|가구' OR b.user_types !~ '소상공인|법인|시설|단체'
                   OR b.target ~ '주민등록|거주')
            ORDER BY b.level = 'city', b.household_types = '{}', cardinality(b.age_groups) IN (0, 5), b.title, b.id
            """,
            {"district": district, "ages": age_groups, "household": household_type},
        ).fetchall()

    def get(self, benefit_id: str) -> dict | None:
        return self.conn.execute(
            """SELECT b.*, s.name AS source_name, s.agency AS source_agency FROM benefits b JOIN data_sources s ON s.id = b.source_id
               WHERE b.id = %s AND b.withdrawn_at IS NULL""",
            (benefit_id,),
        ).fetchone()


@dataclass(frozen=True)
class DocumentRow:
    id: str
    title: str
    provider: str
    url: str
    district_code: str | None
    category: str
    license: str
    base_date: date | None
    content_sha256: str
    body: str
    source_id: str


class DocumentRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def list_active(self) -> list[dict]:
        return self.conn.execute(
            """SELECT t.*, d.name AS district FROM documents t LEFT JOIN districts d ON d.code = t.district_code
               WHERE t.withdrawn_at IS NULL ORDER BY t.id"""
        ).fetchall()

    def upsert(self, row: DocumentRow) -> str:
        """'inserted' | 'updated' | 'unchanged'. 트랜잭션 안에서 호출한다."""
        found = self.conn.execute(
            """
            INSERT INTO documents AS t (id, title, provider, url, district_code, category, license, base_date, content_sha256, body, source_id)
            VALUES (%(id)s, %(title)s, %(provider)s, %(url)s, %(district_code)s, %(category)s, %(license)s, %(base_date)s, %(content_sha256)s, %(body)s, %(source_id)s)
            ON CONFLICT (id) DO UPDATE SET
                title = EXCLUDED.title, provider = EXCLUDED.provider, url = EXCLUDED.url, district_code = EXCLUDED.district_code,
                category = EXCLUDED.category, license = EXCLUDED.license, base_date = EXCLUDED.base_date, content_sha256 = EXCLUDED.content_sha256,
                body = EXCLUDED.body, source_id = EXCLUDED.source_id, collected_at = now(), withdrawn_at = NULL,
                updated_at = CASE WHEN t.withdrawn_at IS NOT NULL OR
                    (t.title, t.provider, t.url, t.district_code, t.category, t.license, t.base_date, t.content_sha256, t.source_id)
                    IS DISTINCT FROM
                    (EXCLUDED.title, EXCLUDED.provider, EXCLUDED.url, EXCLUDED.district_code, EXCLUDED.category, EXCLUDED.license,
                     EXCLUDED.base_date, EXCLUDED.content_sha256, EXCLUDED.source_id)
                    THEN now() ELSE t.updated_at END
            RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed
            """,
            vars(row),
        ).fetchone()
        return "inserted" if found["inserted"] else "updated" if found["changed"] else "unchanged"

    _META = """t.id, t.title, t.provider, t.url, t.category, t.license, t.base_date, t.content_sha256, t.source_id,
               d.name AS district"""

    def current(self, ids: list[str], *, body: bool = False, lock: bool = False) -> dict[str, dict]:
        """지금 제공 중인(철회되지 않은) 문서의 현재 값. 철회됐거나 없는 문서는 결과에 없다.
        lock=True면 트랜잭션이 끝날 때까지 그 행의 변경을 막는다(색인 활성화 검사용)."""
        rows = self.conn.execute(
            f"""SELECT {self._META}{', t.body' if body else ''} FROM documents t LEFT JOIN districts d ON d.code = t.district_code
                WHERE t.id = ANY(%s) AND t.withdrawn_at IS NULL ORDER BY t.id{' FOR SHARE OF t' if lock else ''}""",
            (ids,),
        ).fetchall()
        return {r["id"]: r for r in rows}

    def all_current(self, *, lock: bool = False) -> list[dict]:
        """제공 중인 모든 문서의 메타데이터(본문 제외)"""
        return self.conn.execute(
            f"""SELECT {self._META} FROM documents t LEFT JOIN districts d ON d.code = t.district_code
                WHERE t.withdrawn_at IS NULL ORDER BY t.id{' FOR SHARE OF t' if lock else ''}"""
        ).fetchall()

    def withdraw_except(self, ids: list[str]) -> int:
        return self.conn.execute(
            "UPDATE documents SET withdrawn_at = now() WHERE withdrawn_at IS NULL AND id <> ALL(%s)", (ids,)
        ).rowcount

    def set_chunk_counts(self, counts: dict[str, int]) -> None:
        for document_id, count in counts.items():
            self.conn.execute("UPDATE documents SET chunk_count = %s WHERE id = %s", (count, document_id))


class VectorIndexRepository:
    """벡터 컬렉션 이력. 검색에는 active 하나만 쓴다."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def active(self) -> dict | None:
        return self.conn.execute("SELECT * FROM vector_indexes WHERE status = 'active'").fetchone()

    def begin(self, collection: str, embedding_model: str, dimension: int, settings: dict, content_sha256: str) -> int:
        return self.conn.execute(
            """INSERT INTO vector_indexes (collection, embedding_model, dimension, settings, content_sha256, status)
               VALUES (%s, %s, %s, %s, %s, 'building') RETURNING id""",
            (collection, embedding_model, dimension, Jsonb(settings), content_sha256),
        ).fetchone()["id"]

    def activate(self, index_id: int, document_count: int, chunk_count: int) -> None:
        """트랜잭션 안에서 호출한다. 이전 active는 retired로 남기고 컬렉션은 지우지 않는다."""
        self.conn.execute("UPDATE vector_indexes SET status = 'retired' WHERE status = 'active'")
        self.conn.execute(
            "UPDATE vector_indexes SET status = 'active', activated_at = now(), document_count = %s, chunk_count = %s WHERE id = %s AND status = 'building'",
            (document_count, chunk_count, index_id),
        )

    def fail(self, index_id: int) -> None:
        self.conn.execute("UPDATE vector_indexes SET status = 'failed' WHERE id = %s AND status = 'building'", (index_id,))


class DataSourceRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def list(self) -> list[dict]:
        return self.conn.execute(
            "SELECT id, name, agency, usage_terms, update_cycle, url, base_date, collected_at FROM data_sources ORDER BY id"
        ).fetchall()

    def is_collected(self, source_id: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM data_sources WHERE id = %s AND collected_at IS NOT NULL", (source_id,)
        ).fetchone() is not None

    def mark_collected(self, source_id: str, base_date: date) -> None:
        self.conn.execute(
            "UPDATE data_sources SET base_date = %s, collected_at = now(), updated_at = now() WHERE id = %s", (base_date, source_id)
        )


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

    def mark_succeeded(self, job_id: UUID, processed_count: int, base_date: date | None, stats: dict[str, int] | None = None) -> dict | None:
        return self.conn.execute(
            """UPDATE collection_jobs SET status = 'succeeded', finished_at = now(), processed_count = %s, base_date = %s, stats = %s
               WHERE id = %s AND status = 'running' RETURNING *""",
            (processed_count, base_date, None if stats is None else Jsonb(stats), job_id),
        ).fetchone()

    def mark_failed(self, job_id: UUID, failure_code: str, kept_existing_data: bool, stats: dict[str, int] | None = None) -> dict | None:
        return self.conn.execute(
            """UPDATE collection_jobs SET status = 'failed', finished_at = now(), failure_code = %s, kept_existing_data = %s, stats = %s
               WHERE id = %s AND status IN ('queued', 'running') RETURNING *""",
            (failure_code, kept_existing_data, None if stats is None else Jsonb(stats), job_id),
        ).fetchone()

    def fail_running(self, dataset: str, failure_code: str) -> int:
        """실행 프로세스가 없는 것이 확인된 작업을 실패로 정리한다(반영은 한 트랜잭션이므로 기존 데이터는 그대로다)."""
        return self.conn.execute(
            """UPDATE collection_jobs SET status = 'failed', finished_at = now(), failure_code = %s, kept_existing_data = true
               WHERE dataset = %s AND status = 'running'""",
            (failure_code, dataset),
        ).rowcount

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
