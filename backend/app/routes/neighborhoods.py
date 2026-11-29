"""동네 추천·비교(FR-007·008·009, COMP-06). 생활 조건은 POST 본문(추천)·서버 세션(비교의 선호 시설)에서만 읽는다."""
from fastapi import APIRouter, Request

from app.errors import ApiError
from app.neighborhoods import (
    APPROXIMATE_NOTE, MISSING_NOTES, WEIGHTS, WORKPLACE_DISTANCE_NOTE, WORKPLACE_NOTE, RecommendUnavailable, compare, db_sources, item_json, recommend, source_ids,
)
from app.routes.session import session_tokens
from app.schemas import CompareRequest, LivingConditions

router = APIRouter(prefix="/api/neighborhoods", tags=["neighborhoods"])


def _sources(request: Request, conn):
    factory = getattr(request.app.state, "neighborhood_sources", None)  # 테스트·개발용 Mock 제공자(합성 자료) 주입 지점
    settings = request.app.state.settings
    # 내부 검증용 전월세 CSV는 명시적인 개발 전용 설정에서만(기본·운영 차단). API 통계가 있으면 CSV는 쓰지 않는다.
    csv_allowed = settings.rent_csv_internal_enabled and settings.app_env == "development"
    return factory(conn) if factory else db_sources(conn, request.app.state.map_service, rent_csv_allowed=csv_allowed)


def _source_list(conn, ids: list[str]) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, agency, url, base_date FROM data_sources WHERE id = ANY(%s) AND url IS NOT NULL ORDER BY id", (ids,)
    ).fetchall()
    return [{"title": r["name"], "provider": r["agency"], "url": r["url"],
             "baseDate": r["base_date"].isoformat() if r["base_date"] else None} for r in rows]


def _coverage(result: dict) -> dict:
    notes = [MISSING_NOTES[m] for m in result["missing"] if m in MISSING_NOTES]
    notes += [APPROXIMATE_NOTE] if result.get("approximate") else []
    return {
        # 근사(시설을 일부 후보만 검색)도 완전한 추천으로 표시하지 않는다.
        "complete": result["complete"] and not result.get("approximate"), "missing": result["missing"],
        "approximate": result.get("approximate", False), "componentsUsed": result.get("componentsUsed", []),
        "notes": notes + ([WORKPLACE_DISTANCE_NOTE] if "workplace" in result.get("componentsUsed", [])
                          else [] if any(m.startswith("WORKPLACE_") for m in result["missing"]) else [WORKPLACE_NOTE]),
        "excludedInsufficientRent": result.get("excludedInsufficientRent"),
        "weights": WEIGHTS, "policy": "provisional",  # 점수 공식·가중치는 팀 합의 전 임시 정책
        "distanceKind": "straight_line", "facilityCountBasis": "kakao_search_results",
    }


@router.post("/recommend", summary="동네 추천 FR-007·008")
def recommend_neighborhoods(body: LivingConditions, request: Request) -> dict:
    with request.app.state.db.connection() as conn:
        try:
            result = recommend(body.to_session(), _sources(request, conn))
        except RecommendUnavailable:
            raise ApiError(503, "DATA_UNAVAILABLE", retryable=False) from None
        neighborhoods = []
        for rank, item in enumerate(result["items"], 1):
            entry = item_json(item, result["missing"], rank)
            entry["sources"] = _source_list(conn, source_ids([item]))
            neighborhoods.append(entry)
    return {"neighborhoods": neighborhoods, "coverage": _coverage(result)}


@router.post("/compare", summary="동네 비교 FR-009")
def compare_neighborhoods(body: CompareRequest, request: Request) -> dict:
    found = request.app.state.sessions.resolve(session_tokens(request), touch=False)
    conditions = found.data.conditions if found.data else None
    with request.app.state.db.connection() as conn:
        try:
            result = compare(body.ids, conditions, _sources(request, conn))
        except RecommendUnavailable:
            raise ApiError(503, "DATA_UNAVAILABLE", retryable=False) from None
        except KeyError:
            raise ApiError(404, "NOT_FOUND") from None
        items = []
        for entry in result["items"]:
            entry["sources"] = _source_list(conn, entry.pop("sourceIds"))
            items.append(entry)
    return {"neighborhoods": items, "coverage": {
        "missing": result["missing"], "notes": [MISSING_NOTES[m] for m in result["missing"] if m in MISSING_NOTES],
        "facilitiesFromSession": conditions is not None, "distanceKind": "straight_line", "facilityCountBasis": "kakao_search_results",
    }}
