"""RDB Repository(COMP-13). 모든 SQL은 매개변수 바인딩(%s)만 쓰고 문자열로 값을 이어 붙이지 않는다(SQL Injection 방어).

혜택(DATA-01)·아파트 전월세(DATA-02, API·CSV 대체)·도시철도역(DATA-03)·생활쓰레기 배출 규칙(DATA-04)·학교(DATA-05)·행정동·데이터 출처 저장소를 구현했다.
"""
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb
from datetime import date

from .school_addresses import address_key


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
    address: str | None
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
        current_key = address_key(row.address)
        same_location = False
        if current_key is not None:
            location = self.conn.execute(
                """SELECT location_address FROM schools WHERE id = %s AND source_id = %s AND location_address IS NOT NULL
                   AND location_address IS DISTINCT FROM %s FOR UPDATE""",
                (row.id, row.source_id, row.address),
            ).fetchone()
            same_location = location is not None and address_key(location["location_address"]) == current_key
        # 열 이름은 위의 고정 목록에서만 만들고 값은 모두 바인딩한다.
        found = self.conn.execute(
            f"""
            INSERT INTO schools AS s (id, {columns}, source_id) VALUES (%(id)s, {values}, %(source_id)s)
            ON CONFLICT (id) DO UPDATE SET {updates}, collected_at = now(), withdrawn_at = NULL,
                location_address = CASE WHEN %(same_location)s THEN EXCLUDED.address ELSE s.location_address END,
                updated_at = CASE WHEN s.withdrawn_at IS NOT NULL OR ({old}) IS DISTINCT FROM ({new}) THEN now() ELSE s.updated_at END
            WHERE s.source_id = EXCLUDED.source_id
            RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed
            """,
            vars(row) | {"same_location": same_location},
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
            """SELECT id, address, lat, location_address, location_record_id, location_source_id,
                      location_anchor_lat, location_anchor_lng FROM schools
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
                location_anchor_lat = CASE WHEN s.lat IS NULL THEN %(lat)s ELSE s.location_anchor_lat END,
                location_anchor_lng = CASE WHEN s.lng IS NULL THEN %(lng)s ELSE s.location_anchor_lng END,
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

    def hold_location(self, school_id: str, row, shift_m: int | None, refreshed_address: str | None = None) -> None:
        """기존 좌표·출처는 두고 새 파일이 제시한 좌표를 검토 대상으로만 기록한다(독립 검증 S3).

        refreshed_address: 주소 표기만 바뀐 경우(정규화 키 같음)의 현재 주소. 연결 근거 주소만 그 표기로 맞춘다(좌표·출처는 그대로).
        """
        self.conn.execute(
            """UPDATE schools SET location_review = %(reason)s, location_review_lat = %(lat)s, location_review_lng = %(lng)s,
                   location_review_record_id = %(record)s, location_review_shift_m = %(shift)s, location_review_at = now(),
                   location_address = CASE WHEN %(addr)s::text IS NOT NULL AND address = %(addr)s::text THEN %(addr)s::text
                                           ELSE location_address END
               WHERE id = %(id)s AND lat IS NOT NULL""",
            {"lat": row.lat, "lng": row.lng, "record": row.record_id, "shift": shift_m, "id": school_id, "addr": refreshed_address,
             "reason": "COORDINATE_BASELINE_MISSING" if shift_m is None else "COORDINATE_JUMP"},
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
              AND s.location_source_id = 'DATA-05-LOC' AND s.location_review IS DISTINCT FROM 'COORDINATE_BASELINE_MISSING'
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
                   CASE WHEN location_valid THEN s.lat END AS lat,
                   CASE WHEN location_valid THEN s.lng END AS lng,
                   s.location_source_id, s.location_base_date, (s.lat IS NOT NULL AND NOT location_valid) AS location_stale,
                   s.location_review, s.address_status,
                   CASE WHEN s.founded_on > (now() AT TIME ZONE 'Asia/Seoul')::date THEN 'planned' ELSE 'operating' END AS opening_status,
                   s.base_date, s.collected_at, s.source_id
            FROM schools s LEFT JOIN districts d ON d.code = s.district_code
            CROSS JOIN LATERAL (SELECT s.location_address IS NOT DISTINCT FROM s.address
                AND s.location_source_id IS NOT DISTINCT FROM 'DATA-05-LOC'
                AND s.location_review IS DISTINCT FROM 'COORDINATE_BASELINE_MISSING' AS location_valid) AS loc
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


@dataclass(frozen=True)
class RentRow:
    """DATA-02 아파트 전월세 거래 1건(만원·㎡). 마지막 필드는 수집 시각이어야 한다(내용 비교에서 뺀다)."""
    district_code: str
    contract_month: date
    legal_dong_name: str
    legal_dong_code: str | None
    jibun: str | None
    apartment_name: str
    apt_seq: str | None
    contract_date: date
    deposit_manwon: int
    monthly_rent_manwon: int
    area_m2: object  # Decimal | None (전용면적은 선택 항목)
    floor: int | None
    build_year: int | None
    contract_type: str | None
    contract_term: str | None
    renewal_right_used: bool | None
    prev_deposit_manwon: int | None
    prev_monthly_rent_manwon: int | None
    source_id: str
    collected_at: object  # datetime


# 면적이 없으면 NULL(구간 통계에서 빠지고 'all'에만 들어간다).
_AREA_BAND_SQL = "CASE WHEN area_m2 IS NULL THEN NULL WHEN area_m2 <= 60 THEN 'le60' WHEN area_m2 <= 85 THEN '60to85' ELSE 'gt85' END"
AREA_BANDS = ("all", "le60", "60to85", "gt85")


class RentRepository:
    """DATA-02 거래·수집 단위·통계. 법정동 이름은 원문 그대로이며 행정동으로 바꾸지 않는다."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def partitions(self, keys: list[tuple[str, date]]) -> dict[tuple[str, date], dict]:
        if not keys:
            return {}
        rows = self.conn.execute(
            """SELECT p.* FROM apt_rent_partitions p
               JOIN unnest(%s::text[], %s::date[]) AS k(district_code, contract_month)
                 ON p.district_code = k.district_code AND p.contract_month = k.contract_month""",
            ([k[0] for k in keys], [k[1] for k in keys]),
        ).fetchall()
        return {(r["district_code"], r["contract_month"]): r for r in rows}

    def partition_counts(self) -> dict[tuple[str, date], int]:
        rows = self.conn.execute("SELECT district_code, contract_month, row_count FROM apt_rent_partitions").fetchall()
        return {(r["district_code"], r["contract_month"]): r["row_count"] for r in rows}

    def replace_partition(self, district_code: str, month: date, rows: list[RentRow]) -> int:
        """해당 (구·군, 연월)의 기존 거래를 지우고 새 거래를 넣는다. 지운 행 수를 돌려준다. 트랜잭션 안에서 호출한다."""
        deleted = self.conn.execute(
            "DELETE FROM apt_rent_transactions WHERE district_code = %s AND contract_month = %s", (district_code, month)
        ).rowcount
        if rows:
            with self.conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO apt_rent_transactions (district_code, contract_month, seq, legal_dong_name, legal_dong_code, jibun,
                           apartment_name, apt_seq, contract_date, deposit_manwon, monthly_rent_manwon, area_m2, floor, build_year, contract_type,
                           contract_term, renewal_right_used, prev_deposit_manwon, prev_monthly_rent_manwon, source_id, collected_at)
                       VALUES (%(district_code)s, %(contract_month)s, %(seq)s, %(legal_dong_name)s, %(legal_dong_code)s, %(jibun)s,
                           %(apartment_name)s, %(apt_seq)s, %(contract_date)s, %(deposit_manwon)s, %(monthly_rent_manwon)s, %(area_m2)s, %(floor)s,
                           %(build_year)s, %(contract_type)s, %(contract_term)s, %(renewal_right_used)s, %(prev_deposit_manwon)s,
                           %(prev_monthly_rent_manwon)s, %(source_id)s, %(collected_at)s)""",
                    [vars(r) | {"seq": i} for i, r in enumerate(rows, 1)],
                )
        return deleted

    def save_partition(self, district_code, month, result_code, row_count, invalid_count, source_total, digest, collected_at,
                       job_id) -> None:
        self.conn.execute(
            """INSERT INTO apt_rent_partitions (district_code, contract_month, result_code, row_count, invalid_count, source_total,
                   content_sha256, collected_at, job_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (district_code, contract_month) DO UPDATE SET result_code = EXCLUDED.result_code, row_count = EXCLUDED.row_count,
                   invalid_count = EXCLUDED.invalid_count, source_total = EXCLUDED.source_total,
                   content_sha256 = EXCLUDED.content_sha256, collected_at = EXCLUDED.collected_at, job_id = EXCLUDED.job_id""",
            (district_code, month, result_code, row_count, invalid_count, source_total, digest, collected_at, job_id),
        )

    def touch_partition(self, district_code, month, collected_at, job_id) -> None:
        """내용이 같으면 거래는 그대로 두고 마지막 확인 시각만 바꾼다."""
        self.conn.execute(
            "UPDATE apt_rent_partitions SET collected_at = %s, job_id = %s WHERE district_code = %s AND contract_month = %s",
            (collected_at, job_id, district_code, month),
        )

    def missing_partitions(self, districts: list[str], months: list[date]) -> int:
        return self.conn.execute(
            """SELECT count(*) AS n FROM unnest(%s::text[]) d(code) CROSS JOIN unnest(%s::date[]) m(month)
               WHERE NOT EXISTS (SELECT 1 FROM apt_rent_partitions p WHERE p.district_code = d.code AND p.contract_month = m.month)""",
            (districts, months),
        ).fetchone()["n"]

    def window_summary(self, start: date, end: date) -> dict:
        return self.conn.execute(
            "SELECT count(*) AS n, max(contract_date) AS latest FROM apt_rent_transactions WHERE contract_month BETWEEN %s AND %s",
            (start, end),
        ).fetchone()

    def aggregate(self, start: date, end: date) -> list[dict]:
        """(구·군 | 법정동) × 전세/월세 × (전체 | 신규 계약) × (전체 | 전용면적 구간)별 건수·산술 평균·사분위(선형 보간 percentile_cont)."""
        return self.conn.execute(
            f"""
            WITH base AS (
                SELECT district_code, legal_dong_name, housing_type, contract_type, deposit_manwon, monthly_rent_manwon, area_m2,
                       contract_date, {_AREA_BAND_SQL} AS band
                FROM apt_rent_transactions WHERE contract_month BETWEEN %(start)s AND %(end)s
            ), expanded AS (
                SELECT b.*, cs.contract_scope, ab.area_band, sc.scope,
                       CASE WHEN sc.scope = 'district' THEN '' ELSE b.legal_dong_name END AS dong
                FROM base b
                CROSS JOIN (VALUES ('all'), ('new')) cs(contract_scope)
                CROSS JOIN LATERAL (VALUES ('all'), (b.band)) ab(area_band)
                CROSS JOIN (VALUES ('district'), ('legal_dong')) sc(scope)
                WHERE (cs.contract_scope = 'all' OR b.contract_type = 'new') AND ab.area_band IS NOT NULL
            )
            SELECT scope, district_code, dong AS legal_dong_name, housing_type, contract_scope, area_band, count(*) AS n,
                   avg(deposit_manwon) AS dep_avg, avg(monthly_rent_manwon) AS mon_avg,
                   percentile_cont(ARRAY[0.25, 0.5, 0.75]) WITHIN GROUP (ORDER BY deposit_manwon) AS dep,
                   percentile_cont(ARRAY[0.25, 0.5, 0.75]) WITHIN GROUP (ORDER BY monthly_rent_manwon) AS mon,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY area_m2) AS area,
                   max(contract_date) AS latest
            FROM expanded
            GROUP BY scope, district_code, dong, housing_type, contract_scope, area_band
            ORDER BY scope, district_code, dong, housing_type, contract_scope, area_band
            """,
            {"start": start, "end": end},
        ).fetchall()

    def replace_stats(self, rows: list[dict]) -> None:
        self.conn.execute("DELETE FROM apt_rent_stats")
        if rows:
            with self.conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO apt_rent_stats (scope, district_code, legal_dong_name, housing_type, contract_scope, area_band,
                           sample_count, sample_level, deposit_avg, monthly_avg, deposit_p25, deposit_median, deposit_p75, monthly_p25, monthly_median, monthly_p75,
                           area_median_m2, window_start, window_end, latest_contract, computed_at)
                       VALUES (%(scope)s, %(district_code)s, %(legal_dong_name)s, %(housing_type)s, %(contract_scope)s, %(area_band)s,
                           %(sample_count)s, %(sample_level)s, %(deposit_avg)s, %(monthly_avg)s, %(deposit_p25)s, %(deposit_median)s, %(deposit_p75)s, %(monthly_p25)s,
                           %(monthly_median)s, %(monthly_p75)s, %(area_median_m2)s, %(window_start)s, %(window_end)s,
                           %(latest_contract)s, %(computed_at)s)""",
                    rows,
                )

    def save_stats_run(self, start, end, latest, count, missing, computed_at, job_id) -> None:
        self.conn.execute(
            """INSERT INTO apt_rent_stats_runs (id, window_start, window_end, latest_contract, transaction_count, missing_partitions,
                   computed_at, job_id)
               VALUES (1, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end,
                   latest_contract = EXCLUDED.latest_contract, transaction_count = EXCLUDED.transaction_count,
                   missing_partitions = EXCLUDED.missing_partitions, computed_at = EXCLUDED.computed_at, job_id = EXCLUDED.job_id""",
            (start, end, latest, count, missing, computed_at, job_id),
        )

    def stats_run(self) -> dict | None:
        return self.conn.execute("SELECT * FROM apt_rent_stats_runs WHERE id = 1").fetchone()

    def stats_for(self, district_code: str, legal_dong_name: str | None = None, *, contract_scope: str = "all",
                  area_band: str = "all") -> list[dict]:
        """구·군(legal_dong_name=None) 또는 법정동의 전세·월세 통계. 거래가 없는 유형은 행이 없다."""
        return self.conn.execute(
            """SELECT * FROM apt_rent_stats WHERE scope = %s AND district_code = %s AND legal_dong_name = %s
                   AND contract_scope = %s AND area_band = %s ORDER BY housing_type""",
            ("district" if legal_dong_name is None else "legal_dong", district_code, legal_dong_name or "", contract_scope, area_band),
        ).fetchall()

    def district_status(self, district_code: str, months: list[date]) -> dict:
        """창 안의 수집 상태: 수집한 달 수, 거래 없음으로 확인한 달 수, 미수집·실패 달 수."""
        row = self.conn.execute(
            """SELECT count(p.district_code) AS collected, count(p.district_code) FILTER (WHERE p.row_count = 0) AS empty
               FROM unnest(%s::date[]) m(month)
               LEFT JOIN apt_rent_partitions p ON p.district_code = %s AND p.contract_month = m.month""",
            (months, district_code),
        ).fetchone()
        return {"collected": row["collected"], "empty": row["empty"], "missing": len(months) - row["collected"]}

    def budget_fit(self, district_code: str, legal_dong_name: str | None, start: date, end: date, *, housing_type: str,
                   deposit_max: int | None, monthly_max: int | None, area_band: str = "all") -> dict:
        """예산 안에 든 실제 거래 수·비율. 월세는 보증금과 월세를 '둘 다' 만족한 거래만 센다(따로 비교하지 않는다).

        제한 없음(None)은 그 조건을 적용하지 않는다. 전세는 monthly_max를 쓰지 않는다.
        share는 fit/total(거래가 없으면 None), sample_level은 total 기준(통계와 같은 기준).
        """
        if housing_type not in ("jeonse", "monthly") or area_band not in AREA_BANDS:
            raise ValueError("잘못된 조건")
        row = self.conn.execute(
            f"""SELECT count(*) AS total,
                       count(*) FILTER (WHERE (%(dep)s::int IS NULL OR deposit_manwon <= %(dep)s::int)
                                          AND (%(ht)s = 'jeonse' OR %(mon)s::int IS NULL OR monthly_rent_manwon <= %(mon)s::int)) AS fit
                FROM apt_rent_transactions
                WHERE district_code = %(d)s AND (%(dong)s::text IS NULL OR legal_dong_name = %(dong)s::text)
                  AND contract_month BETWEEN %(start)s AND %(end)s AND housing_type = %(ht)s
                  AND (%(band)s = 'all' OR {_AREA_BAND_SQL} = %(band)s)""",
            {"dep": deposit_max, "mon": monthly_max, "ht": housing_type, "d": district_code, "dong": legal_dong_name,
             "start": start, "end": end, "band": area_band},
        ).fetchone()
        from app.collectors.rent import sample_level  # 순환 import 방지

        share = None if row["total"] == 0 else round(row["fit"] / row["total"], 4)
        return {"total": row["total"], "fit": row["fit"], "share": share,
                "sample_level": "none" if row["total"] == 0 else sample_level(row["total"])}


# ── DATA-03 도시철도역 ────────────────────────────────────────────────────────────────────────

class InvalidCoordinate(ValueError):
    """위도·경도가 숫자가 아니거나 범위를 벗어남"""


@dataclass(frozen=True)
class StationRow:
    """적재할 도시철도역 1건(DATA-03). 확인하지 못한 값은 None."""
    id: str
    name: str
    line: str
    operator: str
    operator_name: str
    line_code: str
    scope: str
    station_no: str
    std_station_no: str | None
    name_en: str | None
    address: str | None
    phone: str | None
    district_code: str | None
    lat: float | None
    lng: float | None
    coord_status: str
    coord_match: str | None
    coord_source_id: str | None
    coord_base_date: date | None
    base_date: date | None
    source_id: str
    source_issue: str | None
    transfer_lines: list[str]
    transfer_group: str | None


_STATION_COLS = tuple(StationRow.__dataclass_fields__)
EARTH_RADIUS_M = 6_371_008.8  # 평균 지구 반지름(IUGG)


def straight_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Haversine 대권 직선거리(m). 도보 거리·이동 시간이 아니다."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def check_coordinate(lat: object, lng: object) -> tuple[float, float]:
    if isinstance(lat, bool) or isinstance(lng, bool) or not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
        raise InvalidCoordinate("coordinate must be a number")
    lat, lng = float(lat), float(lng)
    if not (math.isfinite(lat) and math.isfinite(lng)) or not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        raise InvalidCoordinate("coordinate out of range")
    return lat, lng


class StationRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def count_by_source(self, source_ids: tuple[str, ...]) -> int:
        return self.conn.execute(
            "SELECT count(*) AS n FROM subway_stations WHERE source_id = ANY(%s)", (list(source_ids),)
        ).fetchone()["n"]

    def replace_all(self, source_ids: tuple[str, ...], rows: list[StationRow]) -> dict[str, int]:
        """역을 추가·갱신한다(트랜잭션 안에서 호출). 같은 내용이면 갱신 시각을 바꾸지 않는다.

        삭제는 하지 않는다: 원천 파일에 행이 없다는 사실만으로는 역 폐쇄를 확정할 수 없다(공식 폐쇄 근거를 확인한 별도 삭제
        절차는 미구현). 저장된 역 ID가 새 파일에 없거나, 좌표가 확인된 역이 미확인으로 바뀌면 StationsNotExplained를 던져
        아무것도 바꾸지 않는다. 기존 행은 FOR UPDATE로 잠가 검증과 반영 사이에 바뀌지 않게 한다.
        """
        existing = {
            r["id"]: r["coord_status"]
            for r in self.conn.execute(
                "SELECT id, coord_status FROM subway_stations WHERE source_id = ANY(%s) FOR UPDATE", (list(source_ids),)
            ).fetchall()
        }
        new = {r.id: r for r in rows}
        missing = sorted(set(existing) - set(new))
        downgraded = sorted(i for i, status in existing.items() if status == "verified" and i in new and new[i].coord_status != "verified")
        if missing or downgraded:
            raise StationsNotExplained(missing, downgraded)
        deleted = 0
        cols = ", ".join(_STATION_COLS)
        values = ", ".join(f"%({c})s" for c in _STATION_COLS)
        data_cols = [c for c in _STATION_COLS if c != "id"]
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in data_cols)
        old = ", ".join(f"s.{c}" for c in data_cols)
        new = ", ".join(f"EXCLUDED.{c}" for c in data_cols)
        counts: Counter = Counter()
        for row in rows:
            found = self.conn.execute(
                f"""INSERT INTO subway_stations AS s ({cols}) VALUES ({values})
                    ON CONFLICT (id) DO UPDATE SET {updates}, collected_at = now(),
                        updated_at = CASE WHEN ({old}) IS DISTINCT FROM ({new}) THEN now() ELSE s.updated_at END
                    WHERE s.source_id = ANY(%(_sources)s)
                    RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed""",
                {**vars(row), "_sources": list(source_ids)},
            ).fetchone()
            if found is None:
                raise StationIdConflict(row.id)
            counts["inserted" if found["inserted"] else "updated" if found["changed"] else "unchanged"] += 1
        return {"inserted": counts["inserted"], "updated": counts["updated"], "unchanged": counts["unchanged"], "deleted": deleted}

    def list_all(self, scopes: tuple[str, ...] = ("core", "adjacent", "extended")) -> list[dict]:
        return self.conn.execute(
            "SELECT * FROM subway_stations WHERE scope = ANY(%s) ORDER BY scope, line_code, id", (list(scopes),)
        ).fetchall()

    def find_by_name(self, name: str) -> list[dict]:
        """역명(끝의 '역' 유무 무시)이 같은 역 전체. 노선이 다르면 별도 행이다."""
        return self.conn.execute(
            "SELECT * FROM subway_stations WHERE regexp_replace(name, '역$', '') = regexp_replace(%s, '역$', '') ORDER BY scope, line_code, id",
            (name,),
        ).fetchall()

    def summary(self) -> list[dict]:
        return self.conn.execute(
            """SELECT scope, operator, line, line_code, count(*) AS stations, count(lat) AS with_coord,
                      count(*) FILTER (WHERE transfer_group IS NOT NULL) AS in_transfer_group
               FROM subway_stations GROUP BY scope, operator, line, line_code ORDER BY scope, line_code"""
        ).fetchall()

    def nearest(self, lat: object, lng: object, *, limit: int = 3, scopes: tuple[str, ...] = ("core", "adjacent"),
                group_transfers: bool = True, max_distance_m: float | None = None) -> list[dict]:
        """좌표에서 직선거리가 가까운 역. distance_m은 Haversine 직선거리(m, 정수 반올림)이며 도보 거리·이동 시간이 아니다.

        좌표를 확인하지 못한 역은 제외한다. 같은 거리면 역 ID 순(실행마다 같은 순서).
        group_transfers면 같은 환승역 묶음은 가장 가까운 노선 1건만 남기고 lines에 묶음의 노선을 모두 담는다.
        """
        lat, lng = check_coordinate(lat, lng)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be 1..50")
        rows = self.conn.execute(
            """SELECT id, name, line, line_code, operator, operator_name, scope, station_no, address, district_code, lat, lng,
                      transfer_group, coord_base_date, source_id
               FROM subway_stations WHERE scope = ANY(%s) AND coord_status = 'verified' AND lat IS NOT NULL""",
            (list(scopes),),
        ).fetchall()
        measured = sorted(
            ({**r, "distance_exact_m": straight_distance_m(lat, lng, r["lat"], r["lng"])} for r in rows),
            key=lambda r: (r["distance_exact_m"], r["id"]),
        )
        if max_distance_m is not None:
            measured = [r for r in measured if r["distance_exact_m"] <= max_distance_m]
        result: list[dict] = []
        groups: dict[str, dict] = {}
        for r in measured:
            group = r["transfer_group"] if group_transfers else None
            if group and group in groups:
                groups[group]["lines"].append(r["line"])
                continue
            item = {**r, "distance_m": round(r["distance_exact_m"]), "distance_kind": "straight_line", "lines": [r["line"]]}
            if group:
                groups[group] = item
            result.append(item)
        return result[:limit]


class StationIdConflict(Exception):
    """같은 역 ID를 다른 출처가 쓰고 있음"""


class StationsNotExplained(Exception):
    """저장된 역이 새 파일에 없거나(missing) 좌표 확인 상태가 나빠짐(downgraded)"""

    def __init__(self, missing: list[str], downgraded: list[str]):
        super().__init__("stations not explained by new source")
        self.missing, self.downgraded = missing, downgraded


class PublicFileRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def record(self, meta, job_id, *, row_count: int, encoding: str | None, stats: dict | None) -> int:
        return self.conn.execute(
            """INSERT INTO public_data_files (source_id, job_id, download_url, file_name, sha256, size_bytes, encoding, source_base_date,
                   downloaded_at, row_count, stats)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (meta.source_id, job_id, meta.download_url, meta.file_name, meta.sha256, meta.size_bytes, encoding, meta.source_base_date,
             meta.downloaded_at, row_count, None if stats is None else Jsonb(stats)),
        ).fetchone()["id"]

    def latest(self, source_id: str) -> dict | None:
        return self.conn.execute(
            "SELECT * FROM public_data_files WHERE source_id = %s ORDER BY recorded_at DESC, id DESC LIMIT 1", (source_id,)
        ).fetchone()


# ── DATA-04 생활쓰레기 배출 규칙 ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class WasteRuleRow:
    """적재할 배출 규칙 1건(관리구역 1곳 × 배출 종류 1개). 원문 값은 그대로, 해석 값(days·시각)은 확실할 때만."""
    zone_key: str
    district_code: str
    sido_name: str
    sigungu_name: str
    management_area: str
    target_area: str | None
    place_type: str | None
    place: str | None
    waste_type: str
    method: str | None
    days: list[str]
    days_raw: str | None
    days_parsed: bool
    start_time: time | None
    end_time: time | None
    start_time_raw: str | None
    end_time_raw: str | None
    uncollected_days: str | None
    department: str | None
    department_phone: str | None
    provider_code: str | None
    provider_name: str | None
    base_date: date | None
    source_id: str
    source_record_id: str | None = None  # 원천 관리번호(0007)
    source_modified_at: datetime | None = None  # 원천 최종수정시점(0007)


_WASTE_COLS = tuple(WasteRuleRow.__dataclass_fields__)
# 관리구역(원천 1행) 단위 항목. 배출 종류별 항목(방법·요일·시각·장소)은 제외.
_ZONE_COLS = ("zone_key", "sido_name", "sigungu_name", "management_area", "target_area", "place_type", "uncollected_days", "department",
              "department_phone", "provider_code", "provider_name", "base_date", "source_modified_at")
WASTE_TYPES = ("general", "food", "recyclable", "temporary_bulk")


class WasteRecordConflict(Exception):
    """원천 관리번호가 다른 관리구역과 겹침"""


class WasteDeleteMismatch(Exception):
    """D(삭제) 관리번호의 저장 규칙이 다른 구·군에 있음"""


class WasteRulesNotExplained(Exception):
    """저장된 규칙이 새 전체 스냅샷에 없고 D로도 설명되지 않음"""

    def __init__(self, rules: int, districts: int):
        super().__init__("stored rules missing from snapshot")
        self.rules, self.districts = rules, districts


class WasteRuleRepository:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def count(self, source_id: str) -> int:
        return self.conn.execute("SELECT count(*) AS n FROM waste_disposal_rules WHERE source_id = %s", (source_id,)).fetchone()["n"]

    def replace_all(self, source_id: str, rows: list[WasteRuleRow], *, mode: str = "snapshot",
                    deleted_ids: list[tuple[str, str]] | tuple = ()) -> dict[str, int]:
        """규칙 반영(트랜잭션 안에서 호출). 삭제 정책은 두 방식 모두 같다.

        - 파일에 행이 없다는 사실만으로는 지우지 않는다. 삭제는 원천이 D로 표시한 관리번호뿐이며, 저장된 그 관리번호 규칙의
          구·군이 D 행의 구·군과 같아야 한다(다르면 WasteDeleteMismatch로 전체 실패).
        - snapshot: 저장된 규칙(관리번호 또는 관리구역 × 배출 종류)이 파일에 없고 D로도 설명되지 않으면 WasteRulesNotExplained로
          전체 거부한다(구·군·관리구역·종류 누락 모두).
        - incremental: 파일에 없는 규칙과 비어 있는 종류는 그대로 둔다(제공처의 증분 의미 확인 전, 운영 미사용).
        - 같은 관리번호의 관리구역 문구가 바뀌면(같은 구·군) 그 행을 새 관리구역으로 옮긴다. 구·군이 다르면 충돌.
        - 저장된 행을 FOR UPDATE로 잠근 뒤 검증·반영하므로 그 사이에 다른 트랜잭션이 바꾸지 못한다.
        """
        if mode not in ("snapshot", "incremental"):
            raise ValueError("mode must be snapshot or incremental")
        existing = self.conn.execute(
            """SELECT id, zone_key, waste_type, source_record_id, district_code FROM waste_disposal_rules
               WHERE source_id = %s ORDER BY id FOR UPDATE""",
            (source_id,),
        ).fetchall()

        def ident(record_id, zone_key, waste_type):
            return (f"rid:{record_id}" if record_id else f"zone:{zone_key}", waste_type)

        delete_rids = dict(deleted_ids)
        for row in existing:
            rid = row["source_record_id"]
            if rid in delete_rids and row["district_code"] != delete_rids[rid]:
                raise WasteDeleteMismatch(rid)
        to_delete = [r["id"] for r in existing if r["source_record_id"] in delete_rids]
        new_idents = {ident(r.source_record_id, r.zone_key, r.waste_type) for r in rows}
        if mode == "snapshot":
            unexplained = [r for r in existing if r["source_record_id"] not in delete_rids
                           and ident(r["source_record_id"], r["zone_key"], r["waste_type"]) not in new_idents]
            if unexplained:
                raise WasteRulesNotExplained(len(unexplained), len({r["district_code"] for r in unexplained}))
        deleted = 0
        if to_delete:
            deleted = self.conn.execute("DELETE FROM waste_disposal_rules WHERE id = ANY(%s)", (to_delete,)).rowcount
        by_ident = {ident(r["source_record_id"], r["zone_key"], r["waste_type"]): r for r in existing if r["id"] not in set(to_delete)}
        by_zone = {(r["zone_key"], r["waste_type"]): r for r in existing if r["id"] not in set(to_delete)}
        for row in rows:
            holder = by_zone.get((row.zone_key, row.waste_type))
            if holder is not None and (holder["source_record_id"] or row.source_record_id) and \
                    holder["source_record_id"] != row.source_record_id:
                raise WasteRecordConflict("zone already belongs to another source record")
        # 같은 관리번호의 관리구역 문구가 바뀌면 그 관리번호의 저장 행(파일에 없는 종류 포함)을 모두 새 관리구역으로 옮긴다.
        # 관리구역 단위 항목도 새 행으로 맞춘다(증분에서 파일에 없는 종류의 행이 옛 관리구역 문구로 남지 않게).
        new_zone = {r.source_record_id: r for r in rows if r.source_record_id}
        for old in by_ident.values():
            target = new_zone.get(old["source_record_id"])
            if target is None:
                continue
            if old["district_code"] != target.district_code:
                raise WasteRecordConflict("source record moved to another district")
            sets = ", ".join(f"{c} = %({c})s" for c in _ZONE_COLS)
            changed = f"({', '.join(_ZONE_COLS)}) IS DISTINCT FROM ({', '.join(f'%({c})s' for c in _ZONE_COLS)})"
            self.conn.execute(
                f"UPDATE waste_disposal_rules SET {sets}, updated_at = CASE WHEN {changed} THEN now() ELSE updated_at END WHERE id = %(_id)s",
                {**{c: getattr(target, c) for c in _ZONE_COLS}, "_id": old["id"]},
            )
        cols = ", ".join(_WASTE_COLS)
        values = ", ".join(f"%({c})s" for c in _WASTE_COLS)
        data_cols = [c for c in _WASTE_COLS if c not in ("zone_key", "waste_type")]
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in data_cols)
        old_cols = ", ".join(f"w.{c}" for c in data_cols)
        new_cols = ", ".join(f"EXCLUDED.{c}" for c in data_cols)
        counts: Counter = Counter()
        for row in rows:
            try:
                with self.conn.transaction():
                    found = self.conn.execute(
                        f"""INSERT INTO waste_disposal_rules AS w ({cols}) VALUES ({values})
                            ON CONFLICT (zone_key, waste_type) WHERE zone_key IS NOT NULL DO UPDATE SET {updates}, collected_at = now(),
                                updated_at = CASE WHEN ({old_cols}) IS DISTINCT FROM ({new_cols}) THEN now() ELSE w.updated_at END
                            RETURNING (xmax = 0) AS inserted, (updated_at = now()) AS changed""",
                        vars(row),
                    ).fetchone()
            except pg_errors.UniqueViolation as exc:  # 관리번호 유일 인덱스(0008)
                raise WasteRecordConflict("source record id used by another zone") from exc
            counts["inserted" if found["inserted"] else "updated" if found["changed"] else "unchanged"] += 1
        return {"inserted": counts["inserted"], "updated": counts["updated"], "unchanged": counts["unchanged"], "deleted": deleted}

    def stored_base_date(self, source_id: str) -> date | None:
        """현재 저장된 유효 규칙 전체의 최신 데이터기준일(관리구역별 원래 기준일은 각 행에 그대로)."""
        return self.conn.execute("SELECT max(base_date) AS d FROM waste_disposal_rules WHERE source_id = %s", (source_id,)).fetchone()["d"]

    def coverage(self, source_id: str = "DATA-04") -> list[dict]:
        """부산 16개 구·군 전체(자료 없는 구·군은 0건)의 관리구역 수·규칙 수·최근 기준일."""
        return self.conn.execute(
            """SELECT d.code, d.name, count(DISTINCT w.zone_key) AS zones, count(w.id) AS rules, max(w.base_date) AS base_date
               FROM districts d LEFT JOIN waste_disposal_rules w ON w.district_code = d.code AND w.source_id = %s
               GROUP BY d.code, d.name ORDER BY d.code""",
            (source_id,),
        ).fetchall()

    def for_district(self, district: str, waste_type: str | None = None, area: str | None = None) -> dict:
        """구·군(이름 또는 코드)의 배출 규칙을 관리구역별로. 자료가 없으면 available=False·zones=[](다른 지역 규칙으로 대신하지 않음).

        - 관리구역의 place는 원천 '배출장소'(일반·음식물·재활용 공통), 각 규칙의 place는 그 유형의 원천 배출장소다
          (일시적 다량폐기물은 '일시적다량폐기물배출장소', 비어 있으면 null). waste_type을 줘도 관리구역 값은 같다.
        - area를 주면 app.waste_areas.classify로 적용 여부를 판정한다. applies·uncertain만 zones에(match 표시),
          원천이 제외로 표시한 관리구역은 excludedZones에만 둔다. 부분 문자열 일치는 쓰지 않는다.
        """
        from app.waste_areas import classify

        found = self.conn.execute("SELECT code, name FROM districts WHERE code = %s OR name = %s", (district, district)).fetchone()
        if found is None:
            raise ValueError("unknown district")
        if waste_type is not None and waste_type not in WASTE_TYPES:
            raise ValueError("unknown waste type")
        rows = self.conn.execute(
            """SELECT w.*, s.name AS source_name, s.url AS source_url
               FROM waste_disposal_rules w JOIN data_sources s ON s.id = w.source_id
               WHERE w.district_code = %(code)s
               ORDER BY w.management_area, w.target_area NULLS FIRST, w.place_type NULLS FIRST, w.zone_key,
                        array_position(ARRAY['general', 'food', 'recyclable', 'temporary_bulk', 'bulky'], w.waste_type)""",
            {"code": found["code"]},
        ).fetchall()
        zones: dict[str, dict] = {}
        for r in rows:
            zone = zones.setdefault(r["zone_key"], {
                "managementArea": r["management_area"], "targetArea": r["target_area"], "placeType": r["place_type"],
                "place": None, "uncollectedDays": r["uncollected_days"], "department": r["department"],
                "departmentPhone": r["department_phone"], "baseDate": r["base_date"], "sourceRecordId": r["source_record_id"],
                "match": None, "matchReason": None, "rules": [],
            })
            if r["waste_type"] != "temporary_bulk" and zone["place"] is None:
                zone["place"] = r["place"]
            zone["rules"].append({
                "wasteType": r["waste_type"], "method": r["method"], "place": r["place"], "days": r["days"], "daysRaw": r["days_raw"],
                "daysParsed": r["days_parsed"], "startTime": r["start_time"], "endTime": r["end_time"],
                "startTimeRaw": r["start_time_raw"], "endTimeRaw": r["end_time_raw"], "sourceRecordId": r["source_record_id"],
            })
        result, excluded = [], []
        for zone in zones.values():
            if area is not None:
                zone["match"], zone["matchReason"] = classify(area, zone["managementArea"], zone["targetArea"], found["name"])
                if zone["match"] is None:
                    continue
                if zone["match"] == "excluded":
                    excluded.append({"managementArea": zone["managementArea"], "placeType": zone["placeType"],
                                     "targetArea": zone["targetArea"], "reason": zone["matchReason"]})
                    continue
            if waste_type is not None:
                zone["rules"] = [rule for rule in zone["rules"] if rule["wasteType"] == waste_type]
                if not zone["rules"]:
                    continue
            result.append(zone)
        return {
            "districtCode": found["code"], "district": found["name"], "available": bool(rows), "zones": result,
            "excludedZones": excluded, "source": {"name": rows[0]["source_name"], "url": rows[0]["source_url"]} if rows else None,
        }
