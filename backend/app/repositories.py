"""RDB Repository(COMP-13). 모든 SQL은 매개변수 바인딩(%s)만 쓰고 문자열로 값을 이어 붙이지 않는다(SQL Injection 방어).

혜택(DATA-01)·학교(DATA-05)와 데이터 출처 저장소까지 구현했다. 전월세·역·배출정보 조회 저장소는 기능별 실제 연동 단계에서 추가한다.
"""
import math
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
class SchoolRow:
    """적재할 학교 1건(DATA-05 NEIS 학교기본정보). 원천에 없는 값은 None이다. 좌표는 NEIS가 주지 않으므로 이 행에 없다."""
    id: str
    office_code: str
    name: str
    level: str
    kind_name: str
    establishment_type: str | None
    coeducation: str | None
    address: str
    address_detail: str | None
    zip_code: str | None
    phone: str | None
    website: str | None
    jurisdiction: str | None
    high_school_type: str | None
    district_code: str | None
    base_date: date | None
    source_id: str
    founded_on: date | None = None


# NEIS 수집이 쓰는 열. 좌표·좌표 출처 열은 여기에 없으므로 학교 정보를 다시 수집해도 바뀌지 않는다.
_SCHOOL_FIELDS = (
    "office_code", "name", "level", "kind_name", "establishment_type", "coeducation", "address", "address_detail", "zip_code", "phone",
    "website", "jurisdiction", "high_school_type", "district_code", "base_date", "founded_on",
)


class SchoolRepository:
    """학교 기본정보. 수집기는 좌표(lat·lng)를 쓰지 않는다(갱신해도 기존 값 유지, 카카오 좌표 저장은 승인 전 금지)."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def active_count(self, source_id: str) -> int:
        return self.conn.execute(
            "SELECT count(*) AS n FROM schools WHERE source_id = %s AND withdrawn_at IS NULL", (source_id,)
        ).fetchone()["n"]

    def active_ids(self, source_id: str) -> set[str]:
        rows = self.conn.execute("SELECT id FROM schools WHERE source_id = %s AND withdrawn_at IS NULL", (source_id,)).fetchall()
        return {r["id"] for r in rows}

    def upsert(self, row: SchoolRow) -> str:
        """'inserted' | 'updated' | 'unchanged' | 'conflict'(다른 출처가 쓰는 ID라 바꾸지 않음). 트랜잭션 안에서 호출한다."""
        columns = ", ".join(_SCHOOL_FIELDS)
        values = ", ".join(f"%({f})s" for f in _SCHOOL_FIELDS)
        updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in _SCHOOL_FIELDS)
        old = ", ".join(f"s.{f}" for f in _SCHOOL_FIELDS)
        new = ", ".join(f"EXCLUDED.{f}" for f in _SCHOOL_FIELDS)
        # 열 이름은 위의 고정 목록에서만 만들고 값은 모두 바인딩한다.
        found = self.conn.execute(
            f"""
            INSERT INTO schools AS s (id, {columns}, source_id) VALUES (%(id)s, {values}, %(source_id)s)
            ON CONFLICT (id) DO UPDATE SET {updates}, collected_at = now(), withdrawn_at = NULL,
                updated_at = CASE WHEN s.withdrawn_at IS NOT NULL OR ({old}) IS DISTINCT FROM ({new}) THEN now() ELSE s.updated_at END
            WHERE s.source_id = EXCLUDED.source_id
            RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed
            """,
            vars(row),
        ).fetchone()
        if found is None:
            return "conflict"
        return "inserted" if found["inserted"] else "updated" if found["changed"] else "unchanged"

    # ── 좌표(전국초중등학교위치표준데이터 연결) ──
    def active_for_location(self, source_id: str) -> list[dict]:
        return self.conn.execute(
            """SELECT id, name, level, address, district_code, establishment_type, founded_on FROM schools
               WHERE source_id = %s AND withdrawn_at IS NULL ORDER BY id""",
            (source_id,),
        ).fetchall()

    def location_linked_ids(self, location_source_id: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT id FROM schools WHERE location_source_id = %s AND withdrawn_at IS NULL", (location_source_id,)
        ).fetchall()
        return {r["id"] for r in rows}

    def lock_for_location(self, source_id: str) -> dict[str, dict]:
        """좌표 반영 트랜잭션 안에서 학교 행을 잠그고 현재 주소·좌표를 읽는다(독립 검증 S1: 매칭에 쓴 주소와 다시 대조)."""
        rows = self.conn.execute(
            """SELECT id, address, lat, lng, location_address, location_record_id FROM schools
               WHERE source_id = %s AND withdrawn_at IS NULL ORDER BY id FOR UPDATE""",
            (source_id,),
        ).fetchall()
        return {r["id"]: r for r in rows}

    def set_location(self, school_id: str, row, location_source_id: str, file_sha256: str, matched_address: str) -> str:
        """'new' | 'updated' | 'unchanged'. 매칭에 쓴 주소가 지금도 저장된 주소일 때만 쓴다(아니면 LookupError).

        연결 근거 주소(location_address)는 현재 행의 값이 아니라 매칭에 쓴 주소로 남긴다. 검토 보류 표시는 지운다. 트랜잭션 안에서 호출한다.
        """
        found = self.conn.execute(
            """
            UPDATE schools AS s SET lat = %(lat)s, lng = %(lng)s, location_source_id = %(source)s, location_record_id = %(record)s,
                location_base_date = %(base)s, location_address = %(addr)s, location_file_sha256 = %(sha)s,
                location_linked_at = CASE WHEN (s.lat, s.lng, s.location_record_id, s.location_address)
                    IS NOT DISTINCT FROM (%(lat)s::double precision, %(lng)s::double precision, %(record)s, %(addr)s::text)
                    THEN s.location_linked_at ELSE now() END,
                location_review = NULL, location_review_lat = NULL, location_review_lng = NULL, location_review_record_id = NULL,
                location_review_shift_m = NULL, location_review_at = NULL
            FROM (SELECT lat AS old_lat, lng AS old_lng, location_record_id AS old_record, location_address AS old_address
                  FROM schools WHERE id = %(id)s) old
            WHERE s.id = %(id)s AND s.address = %(addr)s
            RETURNING old.old_record IS NULL AS was_new,
                      (old.old_lat, old.old_lng, old.old_record, old.old_address)
                          IS NOT DISTINCT FROM (s.lat, s.lng, s.location_record_id, s.location_address) AS same
            """,
            {"id": school_id, "lat": row.lat, "lng": row.lng, "source": location_source_id, "record": row.record_id,
             "base": row.base_date, "sha": file_sha256, "addr": matched_address},
        ).fetchone()
        if found is None:
            raise LookupError("school_address_changed")
        return "new" if found["was_new"] else "unchanged" if found["same"] else "updated"

    def hold_location(self, school_id: str, row, shift_m: int, refreshed_address: str | None = None) -> None:
        """기존 좌표·출처는 두고 새 파일이 제시한 좌표를 검토 대상으로만 기록한다(독립 검증 S3).

        refreshed_address: 주소 표기만 바뀐 경우(정규화 키 같음)의 현재 주소. 연결 근거 주소만 그 표기로 맞춘다(좌표·출처는 그대로).
        """
        self.conn.execute(
            """UPDATE schools SET location_review = 'COORDINATE_JUMP', location_review_lat = %(lat)s, location_review_lng = %(lng)s,
                   location_review_record_id = %(record)s, location_review_shift_m = %(shift)s, location_review_at = now(),
                   location_address = CASE WHEN %(addr)s::text IS NOT NULL AND address = %(addr)s::text THEN %(addr)s::text
                                           ELSE location_address END
               WHERE id = %(id)s AND lat IS NOT NULL""",
            {"lat": row.lat, "lng": row.lng, "record": row.record_id, "shift": shift_m, "id": school_id, "addr": refreshed_address},
        )

    def location_base_date_max(self, location_source_id: str):
        """실제로 저장된(검토 보류 후보가 아닌) 좌표 중 최신 위치 자료 기준일."""
        return self.conn.execute(
            "SELECT max(location_base_date) AS d FROM schools WHERE location_source_id = %s", (location_source_id,)
        ).fetchone()["d"]

    def near(self, lat: float, lng: float, radius_m: int, *, today: date, levels: list[str] | None = None) -> list[dict]:
        """반경 안의 운영 학교(직선거리순, FR-015 기반). 개교 예정(설립일 > today)·좌표 없음·주소가 바뀐 뒤의 좌표는 뺀다.

        거리는 직선거리(Haversine)이며 실제 이동 거리가 아니다. 좌표가 없는 학교는 결과에 없으므로 화면은 '위치 미확인' 목록을 따로 보여야 한다.
        """
        from app.map_service import LatLng, straight_distance_m, valid_point, valid_radius

        center, radius_m = valid_point(lat, lng), valid_radius(radius_m)
        dlat = radius_m / 111_195.08 * 1.01
        dlng = radius_m / (111_195.08 * max(math.cos(math.radians(center.lat)), 0.01)) * 1.01
        rows = self.conn.execute(
            """
            SELECT s.id, s.name, s.level, s.kind_name, s.establishment_type, s.coeducation, s.address, s.website,
                   d.name AS district_name, s.lat, s.lng, s.location_base_date, s.location_review IS NOT NULL AS location_review_pending
            FROM schools s LEFT JOIN districts d ON d.code = s.district_code
            WHERE s.withdrawn_at IS NULL AND s.lat IS NOT NULL AND s.location_address = s.address
              AND (s.founded_on IS NULL OR s.founded_on <= %(today)s)
              AND (%(levels)s::text[] IS NULL OR s.level = ANY (%(levels)s::text[]))
              AND s.lat BETWEEN %(lat0)s AND %(lat1)s AND s.lng BETWEEN %(lng0)s AND %(lng1)s
            """,
            {"today": today, "levels": levels, "lat0": center.lat - dlat, "lat1": center.lat + dlat,
             "lng0": center.lng - dlng, "lng1": center.lng + dlng},
        ).fetchall()
        found = []
        for r in rows:
            distance = straight_distance_m(center, LatLng(r["lat"], r["lng"]))
            if distance <= radius_m:
                found.append(r | {"distance_m": int(round(distance))})
        return sorted(found, key=lambda r: (r["distance_m"], r["id"]))

    def search(self, *, levels: list[str] | None = None, district_code: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        """학교급·구·군별 목록(이름순). levels·district_code가 None이면 그 조건을 걸지 않는다. 제공 종료된 학교는 뺀다."""
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("limit 1~1000, offset 0 이상")
        return self.conn.execute(
            """
            SELECT s.id, s.name, s.level, s.kind_name, s.establishment_type, s.coeducation, s.address, s.address_detail, s.zip_code,
                   s.phone, s.website, s.jurisdiction, s.high_school_type, s.district_code, d.name AS district_name, s.founded_on,
                   -- 연결 뒤 NEIS 주소가 바뀌었으면(이전 가능성) 좌표를 쓰지 않는다(값은 지우지 않고 재확인 대상).
                   CASE WHEN s.location_address = s.address THEN s.lat END AS lat,
                   CASE WHEN s.location_address = s.address THEN s.lng END AS lng,
                   s.location_source_id, s.location_base_date, (s.lat IS NOT NULL AND s.location_address IS DISTINCT FROM s.address) AS location_stale,
                   s.location_review, s.address_status,
                   CASE WHEN s.founded_on > (now() AT TIME ZONE 'Asia/Seoul')::date THEN 'planned' ELSE 'operating' END AS opening_status,
                   s.base_date, s.collected_at, s.source_id
            FROM schools s LEFT JOIN districts d ON d.code = s.district_code
            WHERE s.withdrawn_at IS NULL
              AND (%(levels)s::text[] IS NULL OR s.level = ANY (%(levels)s::text[]))
              AND (%(district)s::char(5) IS NULL OR s.district_code = %(district)s::char(5))
            ORDER BY s.name, s.id
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            {"levels": levels, "district": district_code, "limit": limit, "offset": offset},
        ).fetchall()

    def count_by(self, *, levels: list[str] | None = None, district_code: str | None = None) -> int:
        return self.conn.execute(
            """SELECT count(*) AS n FROM schools s WHERE s.withdrawn_at IS NULL
                 AND (%(levels)s::text[] IS NULL OR s.level = ANY (%(levels)s::text[]))
                 AND (%(district)s::char(5) IS NULL OR s.district_code = %(district)s::char(5))""",
            {"levels": levels, "district": district_code},
        ).fetchone()["n"]

    def get(self, school_id: str) -> dict | None:
        """opening_status: 설립일이 오늘(KST)보다 미래면 'planned'(개교 예정), 아니면 'operating'. 폐교 여부는 판단하지 않는다."""
        return self.conn.execute(
            """SELECT *, CASE WHEN founded_on > (now() AT TIME ZONE 'Asia/Seoul')::date THEN 'planned' ELSE 'operating' END AS opening_status
               FROM schools WHERE id = %s AND withdrawn_at IS NULL""",
            (school_id,),
        ).fetchone()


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
