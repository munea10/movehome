"""위치 자동완성 GET /api/locations/suggest?q= (FR-006, UC-006 E2).

검증된 좌표가 있는 도시철도역(DATA-03)과 행정동(공식 대표 좌표) 이름만 돌려준다. 돌려주는 이름은 동네 추천·학교 조회의
위치 찾기(app/school_search.resolve_location)가 그대로 찾을 수 있는 형태다(역: 'OO역', 행정동: '구·군 행정동').
입력은 역·동 이름(1~30자)이며 주소 같은 개인정보를 넣지 않도록 화면에서 안내한다. 질의는 로그·응답에 되풀이하지 않는다.
"""
import re
import unicodedata

from fastapi import APIRouter, Request

from app.errors import ApiError

router = APIRouter(prefix="/api/locations", tags=["locations"])
MAX_Q, LIMIT = 30, 8
_CONTROL = re.compile("[\\x00-\\x1f\\x7f]")


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/suggest", summary="역·동 자동완성 FR-006")
def suggest(request: Request, q: str = "") -> dict:
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", q)).strip()
    if not text or len(text) > MAX_Q or _CONTROL.search(text):
        raise ApiError(400, "INVALID_INPUT")
    base = re.sub(r"역$", "", text)
    items: list[dict] = []
    try:
        with request.app.state.db.connection() as conn:
            verified = conn.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'subway_stations' "
                "AND column_name = 'coord_status'").fetchone() is not None
            rows = conn.execute(
                f"""SELECT regexp_replace(name, '역$', '') AS base, string_agg(DISTINCT line, ', ' ORDER BY line) AS lines
                    FROM subway_stations WHERE lat IS NOT NULL {"AND coord_status = 'verified'" if verified else ""}
                      AND regexp_replace(name, '역$', '') LIKE %s ESCAPE '\\'
                    GROUP BY 1 ORDER BY (regexp_replace(name, '역$', '') = %s) DESC, length(regexp_replace(name, '역$', '')), 1 LIMIT %s""",
                (_like(base), base, LIMIT)).fetchall()
            items += [{"label": f"{r['base']}역", "kind": "station", "detail": r["lines"]} for r in rows if r["base"]]
            rows = conn.execute(
                """SELECT a.name, d.name AS district FROM admin_dongs a JOIN districts d ON d.code = a.district_code
                   WHERE a.lat IS NOT NULL AND (a.name LIKE %s ESCAPE '\\' OR d.name || ' ' || a.name LIKE %s ESCAPE '\\')
                   ORDER BY (a.name = %s) DESC, d.name, a.name LIMIT %s""",
                (_like(text), _like(text), text, LIMIT)).fetchall()
            items += [{"label": f"{r['district']} {r['name']}", "kind": "dong", "detail": None} for r in rows]
    except ApiError:
        raise
    except Exception:  # noqa: BLE001 - DB 미연결·스키마 미적용
        raise ApiError(503, "DATA_UNAVAILABLE", retryable=False) from None
    return {"items": items[:LIMIT]}
