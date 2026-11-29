"""외부 API 공통 일일 호출 상한(NFR-009, 비용 관리). PostgreSQL 한 행을 원자적으로 늘려 여러 워커·재시작에서도 한도를 지킨다.

- 날짜: 한국 시간(Asia/Seoul) 자정 기준. 제공자별로 따로 센다(provider: 'kakao_local', 'groq' 등 고정 이름).
- 시도마다 acquire()를 부른다(재시도 포함). 한도를 넘으면 보내지 않는다(QuotaExceeded).
- 저장소(DB)에 접근하지 못하면 세지 못하므로 보내지 않는다(QuotaUnavailable, 안전한 쪽).
- 저장하는 값은 제공자·날짜·건수뿐이다. 요청 본문·주소·질문·인증키·사용자 정보를 저장하지 않는다.
- 합성 시험 호출(synthetic=True)은 실제 사용량과 다른 행에 센다.
- 전송 전에 취소된 예약은 반환한다. 반환 시 DB가 장애면 한도를 보수적으로 차지한다. 제공자 콘솔의 사용량·과금을 대신하지 않는다.
"""
import logging
import re
from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger("movehome.quota")
KST = ZoneInfo("Asia/Seoul")
_PROVIDER = re.compile(r"^[a-z0-9_]{1,40}$")


class QuotaExceeded(Exception):
    """오늘 한도를 다 썼다."""


class QuotaUnavailable(Exception):
    """호출 수를 기록할 수 없다(DB 장애 등). 호출하지 않는다."""


def kst_day(now: datetime) -> date:
    return now.astimezone(KST).date()


class DailyCallQuota:
    def __init__(self, db, provider: str, limit: int, *, synthetic: bool = False, clock: Callable[[], datetime] = lambda: datetime.now(KST)):
        if not _PROVIDER.fullmatch(provider):
            raise ValueError("provider")
        self._db, self.provider, self.limit, self.synthetic, self._clock = db, provider, limit, synthetic, clock

    def acquire(self) -> int:
        """호출 1회를 기록하고 오늘 사용한 수를 돌려준다. 한도를 넘으면 기록하지 않고 QuotaExceeded."""
        return self._acquire(kst_day(self._clock()))

    def reserve(self) -> Callable[[], None]:
        """전송 직전 한도를 확보한다. 쓰기를 시작하지 않은 경우에만 반환한다."""
        day = kst_day(self._clock())
        self._acquire(day)

        def release() -> None:
            try:
                with self._db.connection() as conn:
                    conn.execute(
                        "UPDATE external_call_usage SET used = used - 1, updated_at = now() "
                        "WHERE provider = %s AND usage_day = %s AND synthetic = %s AND used > 0",
                        (self.provider, day, self.synthetic),
                    )
            except Exception as exc:  # noqa: BLE001 - 반환에 실패하면 보수적으로 한도를 계속 차지한다.
                logger.error("quota_release_failed provider=%s type=%s", self.provider, type(exc).__name__)

        return release

    def _acquire(self, day: date) -> int:
        if self.limit <= 0:
            raise QuotaExceeded()
        try:
            with self._db.connection() as conn:
                row = conn.execute(
                    """INSERT INTO external_call_usage AS u (provider, usage_day, synthetic, used) VALUES (%s, %s, %s, 1)
                       ON CONFLICT (provider, usage_day, synthetic) DO UPDATE SET used = u.used + 1, updated_at = now()
                       WHERE u.used < %s
                       RETURNING used""",
                    (self.provider, day, self.synthetic, self.limit),
                ).fetchone()
        except Exception as exc:  # noqa: BLE001 - DB 오류 종류가 다양하다. 세지 못하면 보내지 않는다.
            logger.error("quota_unavailable provider=%s type=%s", self.provider, type(exc).__name__)
            raise QuotaUnavailable() from None
        if row is None:
            logger.warning("quota_exceeded provider=%s", self.provider)
            raise QuotaExceeded()
        return row["used"]

    def used_today(self) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT used FROM external_call_usage WHERE provider = %s AND usage_day = %s AND synthetic = %s",
                (self.provider, kst_day(self._clock()), self.synthetic),
            ).fetchone()
        return row["used"] if row else 0


def usage_rows(conn, day: date) -> list[dict]:
    """관리자 화면용 오늘 사용 현황(제공자·실제/합성·건수)."""
    return conn.execute(
        "SELECT provider, synthetic, used, updated_at FROM external_call_usage WHERE usage_day = %s ORDER BY provider, synthetic", (day,)
    ).fetchall()
