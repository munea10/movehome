"""지원 혜택 목록·상세(FR-010·011, AI-REQ-06, COMP-05 BenefitService).

미리 수집해 둔 PostgreSQL 데이터(DATA-01)만 조회한다. 지원 대상 여부는 판단하지 않으며 '후보'만 돌려준다.
원문에 없는 항목은 만들지 않고 '원문에서 확인' 안내로 표시한다. 아직 한 번도 수집하지 않았으면 빈 결과 대신 503을 돌려준다.
"""
import re
from datetime import date, datetime

from fastapi import APIRouter, Request

from app.benefit_notes import closed_on
from app.collectors.benefits import KST, SOURCE_ID
from app.errors import ApiError
from app.repositories import BenefitRepository, DataSourceRepository
from app.schemas import BenefitDetailResponse, BenefitListResponse, BenefitQuery

router = APIRouter(prefix="/api/benefits", tags=["benefits"])

UNKNOWN = "확인된 정보가 없어요. 공식 원문에서 확인해 주세요."
# 화면이 항상 보여 주는 기본 안내와 겹치지 않으면서 이 문구만으로도 뜻이 통하게 한다(FR-011, AI-REQ-06).
FINAL_CHECK = "최종 자격은 소관 기관에서 확인해야 하며, 금액·기한은 공식 원문을 기준으로 봐 주세요."
# 목록 카드의 요약 문구 앞에 붙이는 안내. 저장된 원문과 상세의 원문은 바꾸지 않는다.
AGE_UNKNOWN_MARK = "※ 연령 조건 확인 필요 · "
AGE_UNKNOWN_NOTE = "공식 자료에 나이 조건이 따로 구분되어 있지 않아 모든 연령대에 보여 드리는 혜택이에요. 지원 대상 원문에서 나이 조건을 확인해 주세요."
LIST_TEXT_MAX = 200
_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


def _short(text: str) -> str:
    """목록 카드용. 전체 문구는 상세에 있다. 금액·기한이 중간에서 잘려 다른 값으로 읽히지 않게 띄어쓰기에서 자르고 '…'를 붙인다."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return UNKNOWN
    if len(text) <= LIST_TEXT_MAX:
        return text
    cut = text[: LIST_TEXT_MAX + 1].rfind(" ")
    # 단위가 떨어진 숫자("200 만원"의 200)나 띄어쓰기 없는 긴 문구의 끝 숫자는 남기지 않는다.
    head = re.sub(r"[\s0-9.,~]+$", "", text[: cut if cut > 0 else LIST_TEXT_MAX])
    return f"{head} …" if head else "자세한 내용은 상세 정보에서 확인해 주세요."


def _today() -> date:
    return datetime.now(KST).date()


def _item(row: dict, today: date) -> dict:
    closed = closed_on(row["apply_period"], today)
    target, method = _short(row["target"]), _short(row["apply_method"].replace("\n", " / "))
    return {
        "id": row["id"], "title": row["title"], "agency": row["agency"], "level": row["level"],
        "target": target if row["age_groups"] else AGE_UNKNOWN_MARK + target, "summary": _short(row["summary"]),
        "applyMethod": f"※ 접수 기간 지남({closed.isoformat()}까지) · {method}" if closed else method,
        "url": row["url"], "baseDate": row["base_date"],
    }


def _notes(row: dict, today: date) -> list[str]:
    notes = []
    if closed_on(row["apply_period"], today):
        notes.append("원문에 적힌 신청 기간이 지났어요(접수 기간 지남). 다음 접수 여부는 소관 기관에 확인해 주세요.")
    if not row["age_groups"]:
        notes.append(AGE_UNKNOWN_NOTE)
    return notes


def _require_collected(conn) -> None:
    if not DataSourceRepository(conn).is_collected(SOURCE_ID):
        raise ApiError(503, "SERVICE_UNAVAILABLE")


@router.post("", summary="혜택 후보 목록 FR-010")
def list_benefits(query: BenefitQuery, request: Request) -> BenefitListResponse:
    with request.app.state.db.connection() as conn:
        _require_collected(conn)
        return list_for(BenefitRepository(conn), query.district, query.ageGroup, query.householdType)


def list_for(repo: BenefitRepository, district: str, age_group: str, household_type: str) -> BenefitListResponse:
    """혜택 화면과 상담이 같은 규칙으로 조회한다."""
    # 자녀 동반 가구는 19세 미만 대상 혜택도 후보에 넣는다(원천의 대상연령이 신청자가 아니라 자녀 나이일 수 있다).
    ages = {age_group} | ({"under-19"} if household_type == "with-children" else set())
    rows = repo.search(district, sorted(ages), household_type)
    today = _today()
    # 구·군 → 부산시 순서 안에서, 조건이 확인되고 접수 기간이 지나지 않은 후보를 먼저 보여 준다(나머지도 빼지 않는다).
    rows.sort(key=lambda r: (r["level"] == "city", closed_on(r["apply_period"], today) is not None, not r["age_groups"]))
    items = [_item(r, today) for r in rows]
    # 조건에 맞는 구·군 혜택이 없어 부산시 전체 혜택만 남은 경우
    fallback = bool(items) and all(item["level"] == "city" for item in items)
    return BenefitListResponse(items=items, isCityWideFallback=fallback)


@router.get("/{benefit_id}", summary="혜택 상세 FR-011")
def get_benefit(benefit_id: str, request: Request) -> BenefitDetailResponse:
    if not _ID.fullmatch(benefit_id):
        raise ApiError(404, "NOT_FOUND")
    with request.app.state.db.connection() as conn:
        _require_collected(conn)
        r = BenefitRepository(conn).get(benefit_id)
    if r is None:
        raise ApiError(404, "NOT_FOUND")
    collected = r["collected_at"].astimezone(KST).date().isoformat()
    return BenefitDetailResponse(
        id=r["id"], title=r["title"], agency=r["agency"], level=r["level"], target=r["target"] or UNKNOWN, summary=r["summary"] or UNKNOWN,
        applyMethod=r["apply_method"] or UNKNOWN, url=r["url"], baseDate=r["base_date"], content=r["content"] or UNKNOWN,
        contact=r["contact"], applyPeriod=r["apply_period"],
        notice=f"{' '.join([FINAL_CHECK, *_notes(r, _today())])} 출처: {r['source_agency']} {r['source_name']}(공공데이터포털), 수집일 {collected}",
    )
