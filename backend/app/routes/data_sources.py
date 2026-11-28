"""데이터 출처(FR-017, NFR-010). 실제 수집 상태만 표시한다.

계약 필드(id, name, agency, usageTerms, updateCycle, baseDate, url)를 유지하고, 수집 상태·최근 수집일은 updateCycle 문구에 함께 적는다.
"""
from fastapi import APIRouter, Request

from app.collectors.benefits import KST
from app.errors import ApiError
from app.repositories import CollectionJobRepository, DataSourceRepository
from app.schemas import DataSourceListResponse

router = APIRouter(tags=["data-sources"])

# 출처 ID → 수집 작업 종류(collection_jobs.dataset). DATA-06(카카오)은 수집·저장하지 않는다.
DATASETS = {
    "DATA-01": "benefits", "DATA-02": "rent", "DATA-03": "stations", "DATA-03-STD": "stations", "DATA-04": "waste", "DATA-05": "schools",
    "DATA-07": "documents",
}


def _cycle(row: dict, job: dict | None) -> str:
    collected = row["collected_at"]
    parts = [row["update_cycle"]] if row["update_cycle"] else []
    parts.append(f"최근 수집 {collected.astimezone(KST).date().isoformat()}" if collected else "미수집(등록 예정)")
    if job and job["status"] == "failed" and (collected is None or job["finished_at"] > collected):
        parts.append("최근 수집 시도 실패(이전 자료 유지)" if collected else "최근 수집 시도 실패")
    return " · ".join(parts)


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
        }
        for r in rows
    ])
