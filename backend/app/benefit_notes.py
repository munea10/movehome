"""혜택 안내 표시(FR-010·011, AI-REQ-06). 지원 자격을 추정하지 않고, 구조화된 값과 명확한 날짜로 확인되는 것만 알린다."""
import re
from datetime import date

# "2026.04.20~2026.05.10", "2026. 8. 10.(월) 09시~8.21.(금) 18시"처럼 전체가 시작일~종료일 하나로만 된 문구
_DAY = r"(?:(?P<{0}y>\d{{4}})[.\-/]\s*)?(?P<{0}m>\d{{1,2}})[.\-/]\s*(?P<{0}d>\d{{1,2}})\.?"
_TIME = r"(?:\s*\([월화수목금토일]\))?(?:\s*\d{1,2}(?::\d{2}|시(?:\s*\d{1,2}분)?))?"
_RANGE = re.compile(rf"\s*{_DAY.format('s')}{_TIME}\s*[~∼～]\s*{_DAY.format('e')}{_TIME}\s*")
_COMPACT = re.compile(r"\s*(?P<sy>\d{4})(?P<sm>\d{2})(?P<sd>\d{2})\s*[~∼～]\s*(?P<ey>\d{4})(?P<em>\d{2})(?P<ed>\d{2})\s*")


def apply_end_date(period: str | None) -> date | None:
    """명확한 신청 종료일. 상시·예산 소진·조건부·여러 기간·연도 불명·날짜 역전 등 조금이라도 불명확하면 None."""
    match = _RANGE.fullmatch(period or "") or _COMPACT.fullmatch(period or "")
    if not match or not match["sy"]:
        return None
    try:
        start = date(int(match["sy"]), int(match["sm"]), int(match["sd"]))
        end = date(int(match["ey"] or match["sy"]), int(match["em"]), int(match["ed"]))
    except ValueError:
        return None
    return end if start <= end else None


def closed_on(period: str | None, today: date) -> date | None:
    """종료일이 오늘(한국 날짜)보다 이르면 그 날짜. 종료 당일은 지난 것으로 보지 않는다. 사업 폐지를 뜻하지 않는다."""
    end = apply_end_date(period)
    return end if end is not None and end < today else None
