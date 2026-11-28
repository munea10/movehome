"""학교 조회(FR-015·016, COMP-07). 주소는 개인정보일 수 있어 POST 본문으로만 받고 응답·로그에 되풀이하지 않는다(찾은 위치 이름만 돌려준다)."""
from datetime import datetime

from fastapi import APIRouter, Request

from app.errors import ApiError
from app.map_service import KST, InvalidMapInput, MapError
from app.school_search import GeocoderUnavailable, SchoolDataUnavailable, search
from app.schemas import SchoolSearchRequest

router = APIRouter(prefix="/api/schools", tags=["schools"])


@router.post("/search", summary="반경 안 초·중·고 FR-015·016")
def search_schools(body: SchoolSearchRequest, request: Request) -> dict:
    today = datetime.now(KST).date()
    try:
        with request.app.state.db.connection() as conn:
            return search(conn, request.app.state.map_service, body.query, body.radiusM, today)
    except InvalidMapInput:
        raise ApiError(400, "INVALID_INPUT") from None
    except SchoolDataUnavailable:
        raise ApiError(503, "DATA_UNAVAILABLE", retryable=False) from None
    except GeocoderUnavailable:
        raise ApiError(503, "GEOCODER_UNAVAILABLE", retryable=False) from None
    except MapError as exc:
        raise ApiError(503, "MAP_UNAVAILABLE", retryable=exc.retryable) from None
