"""물품 사진 배출 안내(FR-014). 사진에서 고른 배출 종류로 선택한 구·군의 DATA-04 규칙을 원문 그대로 안내한다.

분류 체계는 DATA-04가 실제로 제공하는 배출 종류(생활쓰레기·음식물쓰레기·재활용품·일시적 다량폐기물)와 '분류 불가'뿐이다.
대형폐기물·위험물(전지·형광등·의약품·가스용기 등)·판단하기 어려운 물품은 생활쓰레기로 바꾸지 않고 '분류 불가'로 두어 구·군 확인을 안내한다.

규칙 원천(WasteRuleSource)은 DATA-04 저장소(feature/station-waste의 WasteRuleRepository.for_district)와 같은 응답 구조를 받는다.
이 브랜치에는 DATA-04 적재가 없어 기본값은 UnavailableWasteRules(항상 '자료 없음')이며, 실제 연동은 통합 단계에서 한다.

확정 안내 조건(하나라도 아니면 '확인 필요'로 원문 조건과 함께 보여 준다)
- 그 구·군에 해당 배출 종류의 관리구역이 정확히 1곳이고, 지역 판정이 '확인 필요'가 아니며(구·군만 받으므로 판정 없음),
  원천 요일 원문을 확실히 해석했고(daysParsed), 배출 방법 원문이 있다.
- DATA-04 지역 판정 결함 2건(feature/station-waste, 미해결)이 있으므로 관리구역이 여럿이면 어느 곳이 맞는지 정하지 않는다.
"""
from dataclasses import dataclass
from datetime import date, time
from typing import Literal, Protocol

WASTE_TYPES = ("general", "food", "recyclable", "temporary_bulk")
CATEGORIES = (*WASTE_TYPES, "unclassifiable")
CATEGORY_LABEL = {
    "general": "생활쓰레기(종량제)", "food": "음식물쓰레기", "recyclable": "재활용품", "temporary_bulk": "일시적 다량폐기물",
    "unclassifiable": "분류 불가",
}
# VLM이 고를 수 있는 값. 이 중 DATA-04에 없는 종류는 '분류 불가'로 바꾼다(생활쓰레기로 바꾸지 않는다).
VISION_CATEGORIES = (*WASTE_TYPES, "bulky", "hazardous", "unknown")
UNCLASSIFIABLE_REASON = {
    "bulky": "대형폐기물로 보여요. 대형폐기물은 구·군에 신고하고 스티커(수수료)를 붙여 내놓는 경우가 많아요.",
    "hazardous": "전지·형광등·의약품·가스용기처럼 따로 모으는 물품으로 보여요.",
    "unknown": "사진만으로 배출 종류를 정할 수 없어요.",
}
_DAY_LABEL = {"mon": "월", "tue": "화", "wed": "수", "thu": "목", "fri": "금", "sat": "토", "sun": "일"}
Status = Literal["confirmed", "needs_check", "unavailable", "unclassifiable"]


class WasteRuleSource(Protocol):
    def for_district(self, district: str, waste_type: str | None = None, area: str | None = None) -> dict: ...


class DbWasteRules:
    """DATA-04 WasteRuleRepository.for_district(읽기 전용). DB 오류·미수집이면 '자료 없음'으로 돌려준다(다른 지역 규칙으로 대신하지 않음)."""

    def __init__(self, db):
        self._db = db

    def for_district(self, district: str, waste_type: str | None = None, area: str | None = None) -> dict:
        from app.repositories import WasteRuleRepository
        try:
            with self._db.connection() as conn:
                return WasteRuleRepository(conn).for_district(district, waste_type, area)
        except Exception:  # noqa: BLE001 - DB 장애·스키마 미적용. 배출 안내만 '자료 없음'
            return UnavailableWasteRules().for_district(district, waste_type, area)


class UnavailableWasteRules:
    """DATA-04 미연동. 다른 지역 규칙이나 예시로 대신하지 않는다."""

    def for_district(self, district: str, waste_type: str | None = None, area: str | None = None) -> dict:
        return {"district": district, "available": False, "zones": [], "excludedZones": [], "source": None}


@dataclass(frozen=True)
class WasteGuide:
    body: dict
    sources: list[dict]
    answer: str


def classify(category: str) -> tuple[str, str | None]:
    """VLM 값 → (안내 분류, 분류 불가 사유)."""
    if category in WASTE_TYPES:
        return category, None
    return "unclassifiable", UNCLASSIFIABLE_REASON.get(category, UNCLASSIFIABLE_REASON["unknown"])


def _iso(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, (date, time)) else str(value)


def _time_text(rule: dict) -> str | None:
    start, end = rule.get("startTime"), rule.get("endTime")
    if start is not None and end is not None:
        return f"{_iso(start)[:5]}~{_iso(end)[:5]}"
    return None


def _time_raw(rule: dict) -> str | None:
    parts = [p for p in (rule.get("startTimeRaw"), rule.get("endTimeRaw")) if p]
    return " ~ ".join(parts) if parts else None


def _covers_whole(target_area: str | None, district: str) -> bool:
    """대상 지역 원문이 비었거나 구·군 전체를 뜻할 때만 True."""
    text = (target_area or "").replace(" ", "")
    return not text or text in {district, f"{district}전체", f"{district}전역", "전체", "전역", "관내전역", "관내전체"}


def build(item_name: str | None, category: str, district: str, rules: WasteRuleSource) -> WasteGuide:
    waste_type, reason = classify(category)
    base = {
        "itemName": item_name or "확인 불가", "category": waste_type, "categoryLabel": CATEGORY_LABEL[waste_type], "district": district,
        "method": None, "days": [], "time": None, "place": None, "exceptions": None, "baseDate": None, "zones": [],
    }
    if waste_type == "unclassifiable":
        answer = f"{reason} 일반 생활쓰레기로 내놓지 말고 {district} 구청(군청) 안내나 담당 부서에서 배출 방법을 확인해 주세요."
        return WasteGuide(base | {"status": "unclassifiable", "reason": reason}, [], answer)
    found = rules.for_district(district, waste_type)
    zones = [z for z in found.get("zones", []) if any(r.get("wasteType") == waste_type for r in z.get("rules", []))]
    source = found.get("source")
    if not found.get("available") or not zones or not source or not source.get("url"):
        answer = f"{district}의 {CATEGORY_LABEL[waste_type]} 배출 규칙 자료를 확인하지 못했어요. 구청(군청) 안내에서 확인해 주세요."
        return WasteGuide(base | {"status": "unavailable"}, [], answer)
    shown = []
    for zone in zones:
        rule = next(r for r in zone["rules"] if r.get("wasteType") == waste_type)
        shown.append({
            "managementArea": zone.get("managementArea"), "targetArea": zone.get("targetArea"), "method": rule.get("method"),
            "daysRaw": rule.get("daysRaw"), "days": [_DAY_LABEL.get(d, d) for d in rule.get("days") or []] if rule.get("daysParsed") else [],
            "time": _time_text(rule), "timeRaw": _time_raw(rule), "place": rule.get("place") or zone.get("place"),
            "uncollectedDays": zone.get("uncollectedDays"), "department": zone.get("department"),
            "departmentPhone": zone.get("departmentPhone"), "baseDate": _iso(zone.get("baseDate")), "match": zone.get("match"),
        })
    dates = sorted({z["baseDate"] for z in shown if z["baseDate"]})
    sources = [{"title": source.get("name") or "생활쓰레기 배출정보", "provider": "행정안전부 표준데이터(DATA-04)", "url": source["url"],
                "baseDate": dates[-1] if dates else None}]
    single = shown[0] if len(shown) == 1 else None
    # 관리구역이 1곳이어도 대상 지역 원문이 구·군 일부(동·단지·주거 형태 등)로 제한돼 있으면 확정하지 않는다
    # (DATA-04 지역 적용 판정 결함 2건이 미해결이라 구·군만으로 적용 여부를 정할 수 없다).
    whole = single is not None and _covers_whole(single["targetArea"], district)
    confirmed = (
        single is not None and whole and single["match"] != "uncertain" and single["method"] and single["days"] and single["time"] is not None
    )
    body = base | {"zones": shown, "baseDate": dates[-1] if dates else None}
    if confirmed:
        body |= {"status": "confirmed", "method": single["method"], "days": single["days"], "time": single["time"], "place": single["place"],
                 "exceptions": single["uncollectedDays"]}
        answer = f"{district} {CATEGORY_LABEL[waste_type]} 배출 규칙을 공공데이터 원문 기준으로 안내해요. 배출 전에 구·군 최신 안내를 확인해 주세요."
    else:
        body |= {"status": "needs_check"}
        why = f"관리구역이 {len(shown)}곳이라" if len(shown) > 1 else "원문 조건을 확정할 수 없어"
        answer = f"{district}의 {CATEGORY_LABEL[waste_type]} 배출 규칙은 {why} 사는 곳에 맞는 규칙을 직접 확인해야 해요. 관리구역별 원문 조건을 함께 보여 드려요."
    return WasteGuide(body, sources, answer)
