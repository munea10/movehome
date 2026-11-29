"""관리자·예약 수집 실행(FR-018, UC-008, COMP-11 DataCollector).

- 실행할 수 있는 작업은 아래 고정 목록(DATASETS)뿐이다. 요청에서 받은 값은 목록의 키로만 쓰며 셸 명령·파일 경로·URL·SQL로 쓰지 않는다.
- 실제 실행은 각 수집기의 collect()가 한다: 수집기마다 PostgreSQL advisory lock + collection_jobs의 '데이터 종류별 실행 1개'
  고유 인덱스로 중복·동시 실행을 막고, 실패하면 이력에 실패 코드를 남기고 기존 데이터를 유지한다(반영은 한 트랜잭션).
  관리자 수동 실행과 예약 실행이 같은 경로(JobManager.start)를 쓰므로 잠금 정책이 같다.
- 이 브랜치에 수집기가 없거나 운영 승인되지 않은 작업은 실행하지 않고 '실행 불가'와 이유를 보여 준다(성공으로 기록하지 않는다).
"""
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row

from app.cancel import Busy, WorkPool
from app.collectors import CollectError
from app.repositories import CollectionJobRepository, JobConflict

logger = logging.getLogger("movehome.jobs")


@dataclass(frozen=True)
class JobSpec:
    dataset: str
    source_id: str
    name: str
    kind: str  # structured | document
    cycle: str  # 원본 요구사항의 갱신 주기


DATASETS: dict[str, JobSpec] = {s.dataset: s for s in (
    JobSpec("benefits", "DATA-01", "공공서비스(혜택) 정보", "structured", "주 1회"),
    JobSpec("rent", "DATA-02", "아파트 전월세 실거래가", "structured", "월 1회"),
    JobSpec("stations", "DATA-03", "도시철도 역정보", "structured", "노선 변경 시"),
    JobSpec("waste", "DATA-04", "생활쓰레기 배출정보", "structured", "원천 자료 갱신 시"),
    JobSpec("schools", "DATA-05", "학교 기본정보", "structured", "학기별 1회"),
    JobSpec("documents", "DATA-07", "정착 안내 문서", "document", "승인된 문서 갱신 시"),
    JobSpec("rent_csv", "DATA-02-CSV", "전월세 실거래가 CSV(내부 검증용)", "structured", "수동 내려받기"),
    JobSpec("admin_dongs", "ADM-01", "행정동 코드·경계", "structured", "변경 시"),
    # 색인(FR-018): 새 후보 컬렉션을 만든다. 서비스가 쓰는 색인을 바꾸는 것은 설정 변경(사람 승인)으로만 한다.
    JobSpec("benefits_index", "DATA-01", "혜택 근거 색인(벡터, 새 후보 컬렉션)", "index", "혜택 갱신 후 수동"),
    JobSpec("documents_index", "DATA-07", "정착 문서 색인(벡터)", "index", "승인 문서 갱신 후 수동"),
)}

# 실행 불가 사유(화면 문구). 코드는 대문자·숫자·밑줄.
UNAVAILABLE_TEXT = {
    "NOT_INTEGRATED": "이 브랜치에 수집기가 없어요(다른 작업 브랜치 통합 후 연결).",
    "KEY_NOT_CONFIGURED": "서버에 수집용 인증키가 설정되지 않았어요.",
    "LICENSE_REVIEW_PENDING": "문서 이용 조건(공공누리) 승인 대기 중이라 실행하지 않아요.",
    "SOURCE_INQUIRY_PENDING": "원천 API 오류(HTTP_ERROR 04) 문의 답변 대기 중이에요.",
    "FILE_SOURCE_MANUAL": "공식 파일 내려받기가 필요한 수집이라 관리자 화면에서 실행하지 않아요(CLI 수동 실행).",
    "OPEN_DEFECTS": "미해결 결함(좌표 누적 이동·주소 표기 변경·타 지역 주소 검증)이 있어 재수집을 막아 두었어요.",
    "OPERATION_UNVERIFIED": "운영 검증 전이라 갱신을 막아 두었어요(지역 적용 판정 결함 2건 미해결, 공식 파일 수동 내려받기 필요).",
    "CSV_SNAPSHOT_UNVERIFIED": "내부 검증용 CSV이며 스냅숏 교체 전 완전성·이용 조건 확인이 필요해 실행하지 않아요(CLI 수동).",
    "VECTOR_STORE_NOT_CONFIGURED": "벡터 저장소(ChromaDB)나 로컬 임베딩 모델이 설정되지 않아 색인을 만들 수 없어요.",
}
BENEFIT_INDEX_LOCK_ID = 7_201_601

Runner = Callable[[psycopg.Connection, str], None]


def default_runners(settings) -> tuple[dict[str, Runner], dict[str, str]]:
    """(실행기, 실행 불가 사유). 관리자·예약으로 실행할 수 있는 수집기는 DATA-01뿐이다(인증키 필요)."""
    runners: dict[str, Runner] = {}
    # 통합 후 수집기는 모두 이 브랜치에 있다. 아래는 구현됐지만 운영 안전 조건 때문에 관리자·예약 실행을 막는 작업이다
    # (CLI 수동 실행 경로와 각 수집기의 잠금·검증은 그대로).
    blocked = {
        "rent": "SOURCE_INQUIRY_PENDING",  # DATA-02 Open API HTTP_ERROR 04 미해결
        "stations": "FILE_SOURCE_MANUAL",  # 공식 파일 2개 내려받기(fetch) 후 수동 수집
        "waste": "OPERATION_UNVERIFIED",
        "documents": "LICENSE_REVIEW_PENDING",  # 공공누리·RAG 원천 이용 승인 대기(색인도 같음)
        "documents_index": "LICENSE_REVIEW_PENDING",  # 사람 이용 승인 기록 0건(docs/RAG_LICENSE_REVIEW.md)
        "rent_csv": "CSV_SNAPSHOT_UNVERIFIED",
        "admin_dongs": "FILE_SOURCE_MANUAL",
    }
    if settings.data_go_kr_service_key is None:
        blocked["benefits"] = "KEY_NOT_CONFIGURED"
    else:
        key = settings.data_go_kr_service_key

        def benefits(conn: psycopg.Connection, trigger: str) -> None:
            from app.collectors import benefits as collector
            from app.collectors.odcloud import OdcloudClient
            collector.collect(conn, OdcloudClient(key), trigger=trigger)

        runners["benefits"] = benefits
    # DATA-05: 잔여 결함(좌표 누적 이동·주소 표기 변경·타 지역 주소)은 363b59a·0015에서 고쳤다. NEIS 인증키가 있을 때만 실행한다.
    if settings.neis_api_key is None:
        blocked["schools"] = "KEY_NOT_CONFIGURED"
    else:
        neis_key = settings.neis_api_key

        def schools(conn: psycopg.Connection, trigger: str) -> None:
            from app.collectors import schools as collector
            from app.collectors.neis import NeisClient
            collector.collect(conn, NeisClient(neis_key), trigger=trigger)

        runners["schools"] = schools
    from app.embeddings import model_dir
    model_ready = model_dir(settings.embedding_dir).is_dir()
    if not (settings.chroma_host or settings.chroma_persist_dir) or not model_ready:
        blocked["benefits_index"] = "VECTOR_STORE_NOT_CONFIGURED"
    else:
        runners["benefits_index"] = lambda conn, trigger: build_benefit_index(settings, conn, trigger)
    return runners, blocked


def build_benefit_index(settings, conn: psycopg.Connection, trigger: str) -> None:
    """현재 혜택(DATA-01)으로 새 혜택 근거 컬렉션을 만든다. 기존 컬렉션·서비스 설정(BENEFIT_COLLECTION)은 바꾸지 않는다."""
    from datetime import datetime

    from app import benefit_rag
    from app.embeddings import E5Embedder
    from app.vector_store import connect_chroma

    def work(c: psycopg.Connection):
        client = connect_chroma(host=settings.chroma_host, port=settings.chroma_port, persist_dir=settings.chroma_persist_dir)
        if client is None:
            raise CollectError("VECTOR_STORE_NOT_CONFIGURED")
        name, chunks = benefit_rag.build_index(c, client, E5Embedder(settings.embedding_dir), now=datetime.now())
        logger.info("benefit_index_built collection=%s chunks=%d", name, chunks)
        return chunks, None

    locked_job(conn, "benefits_index", trigger, BENEFIT_INDEX_LOCK_ID, work)


class JobUnavailable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class JobBusy(Exception):
    """같은 데이터 종류가 실행 중이다."""


class JobStartFailed(Exception):
    """작업 이력을 만들기 전에 실패했다(DB 연결 등)."""


def job_body(row: dict) -> dict:
    """API 응답 형식(계약 초안 + trigger·createdAt). 오류 원문·통계 세부는 넣지 않는다."""
    return {
        "jobId": str(row["id"]), "dataset": row["dataset"], "status": row["status"], "trigger": row["trigger"],
        "processedCount": row["processed_count"], "createdAt": row["created_at"].isoformat(),
        "finishedAt": row["finished_at"].isoformat() if row["finished_at"] else None,
        "baseDate": row["base_date"].isoformat() if row["base_date"] else None,
        "failureCode": row["failure_code"], "keptExistingData": row["kept_existing_data"],
    }


class JobManager:
    def __init__(self, settings, *, runners: dict[str, Runner] | None = None, blocked: dict[str, str] | None = None,
                 start_wait_s: float = 5.0, max_parallel: int = 2):
        self._settings = settings
        if runners is None:
            runners, default_blocked = default_runners(settings)
            blocked = default_blocked if blocked is None else blocked
        self._runners = runners
        self._blocked = {k: v for k, v in (blocked or {}).items() if k not in runners}
        for dataset in DATASETS:
            if dataset not in self._runners and dataset not in self._blocked:
                self._blocked[dataset] = "NOT_INTEGRATED"
        self._wait = start_wait_s
        self.pool = WorkPool(max_parallel, "collect")

    def unavailable(self, dataset: str) -> str | None:
        if dataset not in DATASETS:
            return "NOT_INTEGRATED"
        return self._blocked.get(dataset)

    def _connect(self) -> psycopg.Connection:
        url = self._settings.database_url
        if url is None:
            raise JobStartFailed()
        # 수집기는 autocommit 연결을 요구한다(단계마다 자기 트랜잭션).
        return psycopg.connect(url.get_secret_value(), autocommit=True, row_factory=dict_row,
                               connect_timeout=self._settings.db_connect_timeout_s, application_name="movehome-collect")

    def start(self, dataset: str, trigger: str, requested_by: int | None = None) -> dict:
        """작업을 시작하고 생성된 작업 이력(queued/running/끝난 상태)을 돌려준다."""
        if dataset not in DATASETS:
            raise JobUnavailable("NOT_INTEGRATED")
        reason = self.unavailable(dataset)
        if reason is not None:
            raise JobUnavailable(reason)
        runner = self._runners[dataset]
        try:
            with self._connect() as conn:
                started_at = conn.execute("SELECT now() AS t").fetchone()["t"]
        except psycopg.Error:
            raise JobStartFailed() from None
        outcome: dict = {}
        done = threading.Event()

        def work() -> None:
            try:
                with self._connect() as conn:
                    runner(conn, trigger)
            except CollectError as exc:
                outcome["code"] = exc.code
            except psycopg.Error as exc:
                outcome["code"] = "DB_ERROR"
                logger.error("collect_db_error dataset=%s type=%s", dataset, type(exc).__name__)
            except Exception as exc:  # noqa: BLE001 - 수집기 예외 원문에 인증키·URL이 섞일 수 있어 종류만 남긴다
                outcome["code"] = "INTERNAL_ERROR"
                logger.error("collect_error dataset=%s type=%s", dataset, type(exc).__name__)
            finally:
                done.set()

        try:
            self.pool.submit(work)
        except Busy:
            raise JobBusy() from None
        deadline = time.monotonic() + self._wait
        while True:
            job = self._find(dataset, started_at)
            if job is not None:
                # 동시에 들어온 다른 요청의 작업일 수 있다: 이 실행이 잠금을 얻지 못해 바로 끝났으면 실행 중으로 알린다.
                if done.wait(0.2) and outcome.get("code") == "ALREADY_RUNNING":
                    raise JobBusy()
                if requested_by is not None:
                    self._attach(job["id"], requested_by)
                logger.info("collect_started dataset=%s trigger=%s", dataset, trigger)
                return job
            if done.is_set():
                job = self._find(dataset, started_at)
                if job is not None:
                    return job
                if outcome.get("code") == "ALREADY_RUNNING":
                    raise JobBusy()
                raise JobStartFailed()
            if time.monotonic() > deadline:
                raise JobStartFailed()
            time.sleep(0.05)

    def _find(self, dataset: str, since) -> dict | None:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM collection_jobs WHERE dataset = %s AND created_at >= %s ORDER BY created_at DESC LIMIT 1", (dataset, since),
            ).fetchone()

    def _attach(self, job_id, account_id: int) -> None:
        try:
            with self._connect() as conn:
                conn.execute("UPDATE collection_jobs SET requested_by = %s WHERE id = %s AND requested_by IS NULL", (account_id, job_id))
        except psycopg.Error:
            logger.warning("collect_requester_not_recorded")


def locked_job(conn: psycopg.Connection, dataset: str, trigger: str, lock_id: int, work: Callable[[psycopg.Connection], tuple[int, object]]) -> dict:
    """수집기의 공통 실행 규칙(기존 DATA-01·07 수집기와 같은 순서). 합성 시험 수집기와 통합할 수집기가 쓴다.
    잠금 → 이전 중단 작업 정리 → 이력 생성 → 한 트랜잭션에서 반영과 성공 기록 → 실패면 실패 기록(기존 데이터 유지)."""
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (lock_id,)).fetchone()["ok"]:
        raise CollectError("ALREADY_RUNNING")
    try:
        jobs = CollectionJobRepository(conn)
        jobs.fail_running(dataset, "ABANDONED")
        try:
            with conn.transaction():
                job_id = jobs.create(dataset, trigger)["id"]
                jobs.mark_running(job_id)
        except JobConflict:
            raise CollectError("ALREADY_RUNNING") from None
        try:
            with conn.transaction():
                count, base_date = work(conn)
                return jobs.mark_succeeded(job_id, count, base_date)
        except BaseException as exc:
            code = exc.code if isinstance(exc, CollectError) else "INTERNAL_ERROR"
            jobs.mark_failed(job_id, code, True)
            if isinstance(exc, CollectError):
                raise
            raise CollectError(code) from None
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
