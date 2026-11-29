"""데이터 출처(FR-017, NFR-010). 실제 수집 상태만 표시한다.

계약 필드(id, name, agency, usageTerms, updateCycle, baseDate, url)를 유지하고, 수집 상태·최근 수집일은 updateCycle 문구에 함께 적는다.
확장(팀 합의 전): status·statusLabel(자료 확보 상태), lastCollectedAt(마지막 성공 수집일), lastAttemptFailed(최근 시도 실패).
baseDate·lastCollectedAt은 성공한 수집만 바꾼다(실패한 최근 시도를 기준일로 보이지 않는다).
다른 작업 브랜치가 등록하는 출처(DATA-02-CSV·DATA-03-STD·DATA-05-LOC·ADM-01·ADM-02·ADDR-01)는 통합 뒤 행이 생기면 같은 규칙으로 표시된다.
"""
from fastapi import APIRouter, Request

from app.collectors.benefits import KST
from app.errors import ApiError
from app.repositories import CollectionJobRepository, DataSourceRepository
from app.schemas import DataSourceListResponse

router = APIRouter(tags=["data-sources"])

# 출처 ID → 수집 작업 종류(collection_jobs.dataset). DATA-06(카카오)은 수집·저장하지 않는다.
# 운영·이용 조건상 고정 상태(수집 여부보다 우선). 이용 조건 문구에 '확인 필요'·'확인 전'이 있으면 check_needed.
FIXED_STATUS = {"DATA-06": "disabled", "DATA-07": "license_pending", "DATA-02-CSV": "internal_only"}
STATUS_LABEL = {
    "collected": "실제 데이터", "not_collected": "미수집", "internal_only": "내부 검증용(사용자 미공개)", "disabled": "운영 비활성화",
    "license_pending": "이용 승인 대기", "check_needed": "이용 조건 확인 필요",
}
DATASETS = {
    "DATA-01": "benefits", "DATA-02": "rent", "DATA-03": "stations", "DATA-03-STD": "stations", "DATA-04": "waste", "DATA-05": "schools",
    "DATA-07": "documents", "SUPP-01": "documents", "DATA-05-LOC": "schools", "DATA-02-CSV": "rent_csv", "ADM-01": "admin_dongs",
    "ADM-02": "admin_dongs", "ADDR-01": "rent_csv",
}


def _cycle(row: dict, job: dict | None) -> str:
    collected = row["collected_at"]
    parts = [row["update_cycle"]] if row["update_cycle"] else []
    parts.append(f"최근 수집 {collected.astimezone(KST).date().isoformat()}" if collected else "미수집(등록 예정)")
    if job and job["status"] == "failed" and (collected is None or job["finished_at"] > collected):
        parts.append("최근 수집 시도 실패(이전 자료 유지)" if collected else "최근 수집 시도 실패")
    return " · ".join(parts)


def status_of(row: dict) -> str:
    if row["id"] in FIXED_STATUS:
        return FIXED_STATUS[row["id"]]
    if "확인 필요" in row["usage_terms"] or "확인 전" in row["usage_terms"]:
        return "check_needed"
    return "collected" if row["collected_at"] else "not_collected"


def _failed_after(row: dict, job: dict | None) -> bool:
    return bool(job and job["status"] == "failed" and (row["collected_at"] is None or job["finished_at"] > row["collected_at"]))


@router.get("/api/data-sources", summary="데이터 출처 FR-017")
def list_data_sources(request: Request) -> DataSourceListResponse:
    with request.app.state.db.connection() as conn:
        rows = [r for r in DataSourceRepository(conn).list() if r["url"]]
        jobs = {job["dataset"]: job for job in CollectionJobRepository(conn).latest_per_dataset()}
    if not rows:
        raise ApiError(503, "SERVICE_UNAVAILABLE")
    return DataSourceListResponse(items=[
        {
            "id": r["id"], "name": r["name"], "agency": r["agency"], "usageTerms": r["usage_terms"],
            "updateCycle": _cycle(r, jobs.get(DATASETS.get(r["id"]))), "baseDate": r["base_date"], "url": r["url"],
            "status": status_of(r), "statusLabel": STATUS_LABEL[status_of(r)],
            "lastCollectedAt": r["collected_at"].astimezone(KST).date().isoformat() if r["collected_at"] else None,
            "lastAttemptFailed": _failed_after(r, jobs.get(DATASETS.get(r["id"]))),
        }
        for r in rows
    ])
