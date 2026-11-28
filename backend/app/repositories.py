"""RDB Repository(COMP-13). 모든 SQL은 매개변수 바인딩(%s)만 쓰고 문자열로 값을 이어 붙이지 않는다(SQL Injection 방어).

혜택(DATA-01)·아파트 전월세(DATA-02)와 데이터 출처 저장소까지 구현했다. 역·학교·배출정보 조회 저장소는 기능별 실제 연동 단계에서 추가한다.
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
