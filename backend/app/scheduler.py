"""예약 수집(FR-018). 원본 요구사항의 갱신 주기를 임시 정책(설정)으로 적용한다. 기본 비활성(SCHEDULER_ENABLED=false).

- 자동 대상: DATA-01 주 1회, DATA-02 월 1회, DATA-05 학기별 1회. 요일·시각·학기 날짜는 설정값(한국 시간)이다.
- 자동 대상 아님: DATA-03(노선 변경 시)·DATA-04(원천 갱신 시)·DATA-07(승인된 문서 갱신 시)은 변경을 알려 주는 공식 경로를
  확인하지 못해 자동 감지하지 않는다(관리자 수동 실행). DATA-06은 정기 수집 대상이 아니다.
- 회차(slot)마다 collection_schedule_runs에 (데이터 종류, 회차)를 INSERT로 먼저 차지한 프로세스만 실행한다
  → 서버 재시작·여러 워커에서도 한 번만. 실행은 관리자 수동 실행과 같은 JobManager.start(같은 수집 잠금)를 쓴다.
- 서버가 꺼져 있어 놓친 회차는 마감 후 scheduler_catchup_hours 안이면 한 번 실행하고, 그보다 오래되면 건너뛴다(기록하지 않음).
- 실행할 수 없는 작업(수집기 미통합·인증키 없음 등)도 회차를 'skipped'와 사유로 남긴다(성공으로 기록하지 않음).
"""
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import psycopg

from app.admin_jobs import JobBusy, JobManager, JobStartFailed, JobUnavailable

logger = logging.getLogger("movehome.scheduler")
KST = ZoneInfo("Asia/Seoul")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MANUAL_NOTE = {
    "stations": "노선 변경 시: 변경을 알려 주는 공식 경로를 확인하지 못해 자동 감지하지 않아요(수동 실행).",
    "waste": "원천 자료 갱신 시: 갱신 알림 경로를 확인하지 못해 자동 감지하지 않아요(수동 실행).",
    "documents": "승인된 문서 갱신 시: 이용 승인 후 수동 실행해요.",
}


@dataclass(frozen=True)
class Policy:
    dataset: str
    kind: str  # weekly | monthly | semester
    spec: str

    def label(self) -> str:
        return {"weekly": "매주", "monthly": "매월", "semester": "학기별"}[self.kind] + f" {self.spec}(한국 시간, 임시 정책)"


def _clock(text: str) -> time:
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text)
    if not match:
        raise ValueError("schedule time")
    return time(int(match[1]), int(match[2]))


def _candidates(policy: Policy, around: date) -> list[tuple[str, datetime]]:
    """around 근처(앞뒤 1주기)의 회차 (slot, 마감 시각) 목록."""
    parts = policy.spec.split()
    if len(parts) != 2:
        raise ValueError("schedule spec")
    at = _clock(parts[1])
    out: list[tuple[str, datetime]] = []
    if policy.kind == "weekly":
        weekday = _DAYS.index(parts[0])
        monday = around - timedelta(days=around.weekday())
        for week in (-1, 0, 1):
            day = monday + timedelta(weeks=week, days=weekday)
            year, number, _ = day.isocalendar()
            out.append((f"{year}-W{number:02d}", datetime.combine(day, at, KST)))
    elif policy.kind == "monthly":
        dom = int(parts[0])
        if not 1 <= dom <= 28:
            raise ValueError("day of month")
        for shift in (-1, 0, 1):
            month = around.month + shift
            year = around.year + (month - 1) // 12
            month = (month - 1) % 12 + 1
            out.append((f"{year}-{month:02d}", datetime.combine(date(year, month, dom), at, KST)))
    else:
        dates = []
        for item in parts[0].split(","):
            m, d = (int(x) for x in item.split("-"))
            dates.append((m, d))
        for year in (around.year - 1, around.year, around.year + 1):
            for m, d in dates:
                day = date(year, m, d)
                out.append((day.isoformat(), datetime.combine(day, at, KST)))
    return sorted(out, key=lambda x: x[1])


def latest_due(policy: Policy, now: datetime) -> tuple[str, datetime] | None:
    past = [c for c in _candidates(policy, now.astimezone(KST).date()) if c[1] <= now]
    return past[-1] if past else None


def next_due(policy: Policy, now: datetime) -> datetime | None:
    future = [c for c in _candidates(policy, now.astimezone(KST).date()) if c[1] > now]
    return future[0][1] if future else None


def policies(settings) -> dict[str, Policy]:
    return {
        "benefits": Policy("benefits", "weekly", settings.schedule_benefits),
        "rent": Policy("rent", "monthly", settings.schedule_rent),
        "schools": Policy("schools", "semester", settings.schedule_schools),
    }


class Scheduler:
    def __init__(self, settings, db, jobs: JobManager):
        self._settings, self._db, self._jobs = settings, db, jobs
        self.policies = policies(settings)
        for policy in self.policies.values():  # 설정 오류는 시작할 때 드러낸다
            _candidates(policy, date(2026, 1, 1))

    @property
    def enabled(self) -> bool:
        return self._settings.scheduler_enabled

    def tick(self, now: datetime) -> list[dict]:
        """마감된 회차를 실행한다. 이번에 처리한 회차 목록(시험·로그용)."""
        handled = []
        for dataset, policy in self.policies.items():
            due = latest_due(policy, now)
            if due is None or now - due[1] > timedelta(hours=self._settings.scheduler_catchup_hours):
                continue
            slot, due_at = due
            if not self._claim(dataset, slot, due_at):
                continue  # 다른 프로세스·이전 실행이 이미 처리한 회차
            try:
                job = self._jobs.start(dataset, "schedule")
            except JobUnavailable as exc:
                self._finish(dataset, slot, None, exc.code)
            except JobBusy:
                self._finish(dataset, slot, None, "ALREADY_RUNNING")
            except JobStartFailed:
                self._finish(dataset, slot, None, "START_FAILED")
            else:
                self._finish(dataset, slot, job["id"], None)
            handled.append({"dataset": dataset, "slot": slot})
            logger.info("schedule_handled dataset=%s slot=%s", dataset, slot)
        return handled

    def _claim(self, dataset: str, slot: str, due_at: datetime) -> bool:
        with self._db.connection() as conn:
            row = conn.execute(
                """INSERT INTO collection_schedule_runs (dataset, slot, due_at, outcome, skip_code) VALUES (%s, %s, %s, 'skipped', 'CLAIMED')
                   ON CONFLICT (dataset, slot) DO NOTHING RETURNING slot""",
                (dataset, slot, due_at),
            ).fetchone()
        return row is not None

    def _finish(self, dataset: str, slot: str, job_id, skip_code: str | None) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE collection_schedule_runs SET outcome = %s, job_id = %s, skip_code = %s WHERE dataset = %s AND slot = %s",
                ("started" if skip_code is None else "skipped", job_id, skip_code, dataset, slot),
            )

    def last_runs(self, conn: psycopg.Connection) -> dict[str, dict]:
        rows = conn.execute(
            "SELECT DISTINCT ON (dataset) dataset, slot, due_at, outcome, skip_code, job_id FROM collection_schedule_runs ORDER BY dataset, due_at DESC"
        ).fetchall()
        return {r["dataset"]: r for r in rows}
