"""COMP-06 NeighborhoodRecommender: 생활 조건 → 부산 행정동 상위 3곳(FR-007·008)과 동네 비교(FR-009).

자료 의존성(각각 Provider 인터페이스로 바꿔 끼운다. 쓸 수 없으면 '미확보'로 표시하고 값을 만들지 않는다)
- 행정동 목록·대표 좌표: admin_dongs(0001·0012). 행정안전부 행정기관 코드(KIKcd_H) + SGIS 행정동 경계 안 대표점(collectors/admin_dongs.py).
- 전월세 평균(DATA-02): 원천은 법정동 단위다. 공식 연계표(KIKmix, admin_dong_legal_dongs)에서 한 행정동에만 속한 법정동만 쓴다
  (여러 행정동에 걸친 법정동의 거래는 어느 행정동에도 넣지 않아 중복 집계하지 않는다, exclusive_rent_mapping).
  통합 후(integration/movehome-full): DATA-02 Open API 통계(apt_rent_stats, 법정동)를 이 연계로 행정동 평균으로 만든다(ApiRentProvider).
  API 통계가 없을 때만, 명시적인 개발 전용 설정(RENT_CSV_INTERNAL_ENABLED=true, APP_ENV=development)에서 내부 검증용
  DATA-02-CSV 행정동 통계(collectors/rent_csv.admin_stats)를 쓴다(CsvRentProvider). 두 원천은 합산하지 않는다(이중 집계 금지).
  기본값·운영 환경에서는 CSV를 쓰지 않는다(사용자 공개 범위 미확인).
- 가까운 도시철도역(DATA-03): StationRepository.nearest(좌표 검증된 부산교통공사 1~4호선 역, 환승역 묶음, 직선거리).
- 선호 시설(DATA-06): 카카오 카테고리·키워드 검색 결과 수(실제 전체 시설 수가 아님). 꺼져 있거나 운영 차단이면 '미확보'.

점수(임시 구현 정책: 원본 문서에 공식·가중치가 없다. 팀 합의 전)
- 예산 적합도 B ∈ [0,1]: 월세는 max(평균보증금/보증금 상한, 평균월세/월세 상한), 전세는 평균전세금/전세금 상한을 '초과 비율' r로 보고
  r ≤ 1이면 1, r ≥ 1.5면 0, 그 사이는 선형. 평균(산술평균)을 쓴다(중앙값으로 대체하지 않음). 표본 5건 미만(DATA-02 통계 기준과 같음)이면 근거 부족.
- 역 접근성 S ∈ [0,1]: 대표 좌표에서 가장 가까운 역까지 직선거리 d. d ≤ 500m면 1, d ≥ 2,000m면 0, 사이는 선형.
- 선호 시설 F ∈ [0,1]: 시설마다 0.6·min(반경 1km 검색 결과 수, 15)/15 + 0.4·max(0, 1 − 가장 가까운 곳/1,000m)의 평균.
  '역세권(subway-area)'은 S를 그대로 쓴다(추가 호출 없음).
- 총점 = Σ wᵢ·점수ᵢ / Σ wᵢ. 합산하는 구성요소는 비교하는 모든 동네가 함께 가진 요소뿐이다(빠진 점수를 동네마다 다르게 재분배하지 않음).
  기본 w: 예산 0.45, 역 0.25, 시설 0.30.
- 시설 검색은 호출량 때문에 예산·역 점수 상위 CANDIDATES곳에만 한다 → 근사 추천(approximate=true로 표시). 동점은 총점 → 역 거리 → 행정동 코드 순.
- 직장·학교 위치(FR-006)는 아직 점수에 쓰지 않는다(공식 근거 기반 구현 방향은 PROGRESS 참고).
- 추천 이유는 계산한 점수·근거 값으로 만든 결정론적 문장이다(AIService 연결은 후속).
"""
import math
from dataclasses import dataclass, field
from collections.abc import Callable
from typing import Protocol

import psycopg

from app.map_service import FACILITY_CATEGORIES, FACILITY_KEYWORDS, LatLng, MapError, MapService, format_distance, straight_distance_m

# 점수 가중치·기준 거리는 팀 합의 전 임시 개발 정책이다(공식 확정 정책 아님). 쓸 수 있는 요소만 모아 가중치 합으로 나눈다.
WEIGHTS = {"budget": 0.45, "station": 0.25, "facilities": 0.30, "workplace": 0.30}
STATION_FULL_M, STATION_ZERO_M = 500, 2000
# 직장·학교 위치까지 직선거리(실제 통근·이동 시간이 아니다): 3km 이하 1점, 15km 이상 0점
WORKPLACE_FULL_M, WORKPLACE_ZERO_M = 3000, 15000
FACILITY_RADIUS_M, FACILITY_CAP = 1000, 15
BUDGET_ZERO_RATIO = 1.5
MIN_RENT_SAMPLES = 5  # DATA-02(movehome-rent) 통계의 최소 표본 기준과 같다
CANDIDATES = 6
FACILITY_LABELS = {
    "subway-area": "역세권", "mart": "대형마트", "convenience-store": "편의점", "park": "공원", "hospital": "병원", "library": "도서관",
    "gym": "체육시설", "cafe": "카페",
}


# ── 자료 형식 ──
@dataclass(frozen=True)
class Dong:
    code: str  # 행정동 코드 10자리(법정동 코드와 다르다)
    name: str
    district: str
    center: LatLng  # 공식 대표 좌표(구·군청 좌표로 대체하지 않는다)
    source_id: str


@dataclass(frozen=True)
class RentStat:
    housing_type: str  # monthly | jeonse
    avg_deposit: int | None  # 만원
    avg_monthly: int | None  # 만원(전세는 None)
    samples: int
    period: str | None  # 예: '2025-12~2026-11'
    source_id: str
    # 부분 통계 여부: 행정동을 확정하지 못한 거래가 있어 일부만 반영됐으면 False. unlinked는 그런 거래 수(모르면 None).
    complete: bool = True
    unlinked: int | None = None


@dataclass(frozen=True)
class StationHit:
    name: str
    line: str
    distance_m: float  # 직선거리(반올림 전)
    center: LatLng
    source_id: str


@dataclass(frozen=True)
class FacilityHit:
    code: str
    count: int  # 반경 안 검색 결과 수(검색 상한까지)
    at_least: bool  # 결과가 상한에 걸렸거나 불완전 → 'n곳 이상'
    nearest_m: float | None
    places: list[tuple[str, float, LatLng]]  # (이름, 직선거리, 좌표)
    source_id: str


class Missing(Exception):
    """제공자를 쓸 수 없다(자료 미확보·통합 대기·외부 서비스 꺼짐). reason은 고정 코드."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DongProvider(Protocol):
    def dongs(self) -> list[Dong]: ...


class RentProvider(Protocol):
    def stat(self, dong: Dong, housing_type: str) -> RentStat | None: ...


class StationProvider(Protocol):
    def nearest(self, center: LatLng) -> StationHit | None: ...


class FacilityProvider(Protocol):
    def search(self, code: str, center: LatLng) -> FacilityHit: ...


@dataclass(frozen=True)
class Place:
    label: str  # 역·행정동·학교 이름. 주소로 찾은 경우 사용자가 적은 주소를 되풀이하지 않는다
    center: LatLng


@dataclass
class Sources:
    """제공자 묶음. 쓸 수 없는 제공자는 Missing을 던진다."""
    dongs: DongProvider
    rent: RentProvider
    stations: StationProvider
    facilities: FacilityProvider
    # 직장·학교 위치(역·행정동·학교 이름, 카카오 주소 변환이 켜져 있으면 주소). 찾지 못하면 None. 없으면 반영하지 않는다.
    locator: Callable[[str], Place | None] | None = None


# ── 운영 제공자(이 브랜치) ──
def exclusive_rent_mapping(conn: psycopg.Connection) -> tuple[dict[str, list[tuple[str, str]]], int]:
    """행정동 코드 → [(구·군 코드, 법정동 이름)]. 유효한 관할 관계에서 행정동 하나에만 속한 법정동만 넣는다.
    여러 행정동에 걸친 법정동은 거래를 나눌 근거가 없으므로 어느 행정동에도 넣지 않는다(중복 집계 방지). 두 번째 값은 제외한 법정동 수."""
    rows = conn.execute(
        """SELECT l.admin_code, l.legal_code, l.legal_name, count(*) OVER (PARTITION BY l.legal_code) AS shared
           FROM admin_dong_legal_dongs l JOIN admin_dongs a ON a.code = l.admin_code WHERE l.ended_at IS NULL"""
    ).fetchall()
    mapping: dict[str, list[tuple[str, str]]] = {}
    excluded = set()
    for r in rows:
        if r["shared"] > 1:
            excluded.add(r["legal_code"])
            continue
        mapping.setdefault(r["admin_code"], []).append((r["legal_code"][:5], r["legal_name"]))
    return mapping, len(excluded)


class DbDongProvider:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def dongs(self) -> list[Dong]:
        rows = self.conn.execute(
            """SELECT a.code, a.name, d.name AS district, a.lat, a.lng, a.source_id FROM admin_dongs a
               JOIN districts d ON d.code = a.district_code WHERE a.lat IS NOT NULL ORDER BY a.code"""
        ).fetchall()
        if not rows:
            raise Missing("ADMIN_DONGS_NOT_COLLECTED")
        return [Dong(r["code"], r["name"], r["district"], LatLng(r["lat"], r["lng"]), r["source_id"]) for r in rows]


class PendingRentProvider:
    """DATA-02 통계와 공식 법정동↔행정동 연계표가 이 브랜치에 없다. 통합 때 MappedRentProvider로 바꾼다."""

    def stat(self, dong: Dong, housing_type: str) -> RentStat | None:
        raise Missing("RENT_NOT_INTEGRATED")


class MappedRentProvider:
    """공식 연계표(행정동 → 법정동 목록)와 법정동 통계 조회 함수로 행정동 평균을 만든다(표본 수 가중 평균).

    lookup(district_code, legal_dong_name, housing_type) → (avg_deposit, avg_monthly, samples, period) | None.
    통합 시 movehome-rent의 apt_rent_stats(scope·면적 'all'·최근 12개월 평균)를 읽는 함수를 넘긴다.
    """

    def __init__(self, mapping: dict[str, list[tuple[str, str]]], lookup, source_id: str = "DATA-02"):
        self.mapping, self.lookup, self.source_id = mapping, lookup, source_id

    def stat(self, dong: Dong, housing_type: str) -> RentStat | None:
        parts = [self.lookup(dc, name, housing_type) for dc, name in self.mapping.get(dong.code, [])]
        parts = [p for p in parts if p and p[2] > 0]
        samples = sum(p[2] for p in parts)
        if not parts or samples == 0:
            return None
        deposit = round(sum(p[0] * p[2] for p in parts) / samples)
        monthly = round(sum(p[1] * p[2] for p in parts) / samples) if housing_type == "monthly" else None
        periods = {p[3] for p in parts if p[3]}
        return RentStat(housing_type, deposit, monthly, samples, periods.pop() if len(periods) == 1 else None, self.source_id)


class DbStationProvider:
    """DATA-03 StationRepository.nearest(좌표 검증된 1~4호선 역, 환승역은 가장 가까운 노선 1건)를 그대로 쓴다."""

    def __init__(self, conn: psycopg.Connection):
        from app.repositories import StationRepository
        self.repo = StationRepository(conn)
        if not conn.execute("SELECT 1 FROM subway_stations WHERE coord_status = 'verified' AND scope IN ('core', 'adjacent') LIMIT 1").fetchone():
            raise Missing("STATIONS_NOT_COLLECTED")

    def nearest(self, center: LatLng) -> StationHit | None:
        found = self.repo.nearest(center.lat, center.lng, limit=1)
        if not found:
            return None
        best = found[0]
        point = LatLng(best["lat"], best["lng"])
        return StationHit(best["name"], "·".join(best["lines"]), straight_distance_m(center, point), point, best["source_id"])


class ApiRentProvider(MappedRentProvider):
    """DATA-02 Open API 통계(apt_rent_stats: 법정동·전체 계약·전체 면적·최근 12개월)를 공식 연계(한 행정동 전용 법정동만)로 합친다."""

    def __init__(self, conn: psycopg.Connection):
        from app.repositories import RentRepository
        repo = RentRepository(conn)
        if repo.stats_run() is None:
            raise Missing("RENT_NOT_COLLECTED")
        mapping, excluded = exclusive_rent_mapping(conn)
        if not mapping:
            raise Missing("RENT_MAPPING_UNAVAILABLE")
        self.excluded_legal_dongs = excluded

        def lookup(district_code: str, legal_dong: str, housing_type: str):
            row = next((r for r in repo.stats_for(district_code, legal_dong) if r["housing_type"] == housing_type), None)
            if row is None or row["sample_level"] == "insufficient" or row["deposit_avg"] is None:
                return None
            monthly = None if row["monthly_avg"] is None else float(row["monthly_avg"])
            return float(row["deposit_avg"]), monthly, row["sample_count"], f"{row['window_start']:%Y-%m}~{row['window_end']:%Y-%m}"

        super().__init__(mapping, lookup, "DATA-02")


class CsvRentProvider:
    """내부 개발·검증용 DATA-02-CSV 행정동 통계. 명시적 개발 설정에서만 만든다(사용자 서비스 공개 금지)."""

    def __init__(self, conn: psycopg.Connection):
        if not conn.execute("SELECT 1 FROM apt_rent_csv_files WHERE status = 'active' LIMIT 1").fetchone():
            raise Missing("RENT_NOT_COLLECTED")
        self.conn = conn

    def stat(self, dong: Dong, housing_type: str) -> RentStat | None:
        from app.collectors.rent_csv import admin_stats
        found = admin_stats(self.conn, dong.code, housing_type)
        if found is None or found["avg_deposit"] is None:
            return None
        monthly = None if found["avg_monthly"] is None else round(float(found["avg_monthly"]))
        return RentStat(housing_type, round(float(found["avg_deposit"])), monthly, found["samples"], found["period"], found["source_id"],
                        complete=found["complete"], unlinked=found["possible_unlinked"])


def rent_provider(conn: psycopg.Connection, *, csv_allowed: bool):
    """API 통계가 있으면 API만, 없으면(허용된 경우에만) CSV만. 두 원천을 섞지 않는다."""
    try:
        return ApiRentProvider(conn)
    except Missing:
        if not csv_allowed:
            raise
        return CsvRentProvider(conn)


class KakaoFacilityProvider:
    """카카오 카테고리·키워드 검색. 결과 수는 검색 결과 기준이며 실제 전체 시설 수가 아니다."""

    def __init__(self, map_service: MapService):
        if not map_service.available:
            raise Missing("FACILITIES_UNAVAILABLE")
        self.map = map_service

    def search(self, code: str, center: LatLng) -> FacilityHit:
        try:
            if FACILITY_CATEGORIES.get(code):
                result = self.map.nearby(FACILITY_CATEGORIES[code], center, FACILITY_RADIUS_M, max_results=FACILITY_CAP)
            elif code in FACILITY_KEYWORDS:
                result = self.map.nearby_keyword(code, center, FACILITY_RADIUS_M, max_results=FACILITY_CAP)
            else:
                raise Missing("FACILITY_CODE_UNSUPPORTED")
        except MapError as exc:
            raise Missing("FACILITIES_UNAVAILABLE") from exc
        places = [(p.name, straight_distance_m(center, p.center), p.center) for p in result.places]
        return FacilityHit(code, len(places), not result.complete, min((d for _, d, _ in places), default=None), places, "DATA-06")


def _lazy(make):
    """제공자를 만들 때 Missing이 나면 쓸 때마다 같은 Missing을 던지는 대체 객체를 돌려준다."""
    try:
        return make()
    except Missing as exc:
        reason = exc.reason

        class _Unavailable:
            def __getattr__(self, _name):
                def fail(*_a, **_k):
                    raise Missing(reason)
                return fail

        return _Unavailable()


def db_locator(conn: psycopg.Connection, map_service: MapService) -> Callable[[str], Place | None]:
    """학교 조회와 같은 위치 찾기(검증된 역·학교·행정동 이름 → 카카오 주소 변환). 임의 좌표를 만들지 않는다."""
    from datetime import datetime

    from app.map_service import KST, InvalidMapInput
    from app.school_search import GeocoderUnavailable, resolve_location

    def locate(text: str) -> Place | None:
        try:
            found = resolve_location(conn, map_service, text, datetime.now(KST).date())
        except InvalidMapInput:
            return None
        except GeocoderUnavailable:
            raise Missing("WORKPLACE_GEOCODER_UNAVAILABLE") from None
        except MapError:
            raise Missing("WORKPLACE_LOOKUP_FAILED") from None
        if found is None:
            return None
        return Place("입력한 주소" if found.kind == "address" else found.label, found.center)
    return locate


def db_sources(conn: psycopg.Connection, map_service: MapService, *, rent_csv_allowed: bool = False) -> Sources:
    return Sources(_lazy(lambda: DbDongProvider(conn)), _lazy(lambda: rent_provider(conn, csv_allowed=rent_csv_allowed)),
                   _lazy(lambda: DbStationProvider(conn)), _lazy(lambda: KakaoFacilityProvider(map_service)), db_locator(conn, map_service))


# ── 점수 ──
def budget_score(conditions: dict, stat: RentStat) -> tuple[float, float]:
    """(점수, 초과 비율 r). 예산 상한 대비 평균 비율이 1 이하면 1점, 1.5 이상이면 0점."""
    budget = conditions["budget"]
    if conditions["housingType"] == "monthly":
        dep_max, rent_max = budget["depositMax"], budget["monthlyRentMax"]
        r_dep = stat.avg_deposit / dep_max if dep_max else (0.0 if stat.avg_deposit == 0 else math.inf)
        ratio = max(r_dep, stat.avg_monthly / rent_max)
    else:
        ratio = stat.avg_deposit / budget["depositMax"]
    if ratio <= 1:
        return 1.0, ratio
    return max(0.0, 1 - (ratio - 1) / (BUDGET_ZERO_RATIO - 1)), ratio


def station_score(distance_m: float) -> float:
    if distance_m <= STATION_FULL_M:
        return 1.0
    return max(0.0, (STATION_ZERO_M - distance_m) / (STATION_ZERO_M - STATION_FULL_M))


def workplace_score(distance_m: float) -> float:
    if distance_m <= WORKPLACE_FULL_M:
        return 1.0
    return max(0.0, (WORKPLACE_ZERO_M - distance_m) / (WORKPLACE_ZERO_M - WORKPLACE_FULL_M))


def facility_score(hit: FacilityHit) -> float:
    access = 0.0 if hit.nearest_m is None else max(0.0, 1 - hit.nearest_m / FACILITY_RADIUS_M)
    return 0.6 * min(hit.count, FACILITY_CAP) / FACILITY_CAP + 0.4 * access


@dataclass
class Scored:
    dong: Dong
    rent: RentStat | None = None
    budget: tuple[float, float] | None = None
    station: StationHit | None = None
    facilities: dict[str, FacilityHit] = field(default_factory=dict)
    facility_value: float | None = None
    components: dict[str, float] = field(default_factory=dict)
    total: float = 0.0
    used: set[str] = field(default_factory=set)  # 총점에 실제로 넣은 요소(비교하는 모든 동네 공통)
    workplace: tuple[Place, float] | None = None  # (직장·학교 위치, 직선거리 m)


class RecommendUnavailable(Exception):
    def __init__(self, missing: list[str]):
        super().__init__(",".join(missing))
        self.missing = missing


def _total(item: Scored, keys: set[str] | None = None) -> float:
    """keys: 비교하는 모든 동네가 함께 가진 구성요소. 그 밖의 요소는 어느 동네에도 넣지 않는다."""
    used = {k: v for k, v in item.components.items() if keys is None or k in keys}
    weight = sum(WEIGHTS[k] for k in used)
    return sum(WEIGHTS[k] * v for k, v in used.items()) / weight if weight else 0.0


def _common(items: list[Scored]) -> set[str]:
    return set.intersection(*(set(i.components) for i in items)) if items else set()


def recommend(conditions: dict, sources: Sources, *, limit: int = 3) -> dict:
    """상위 limit곳과 근거. 행정동 목록이 없거나 점수 구성요소를 하나도 쓸 수 없으면 RecommendUnavailable."""
    missing: list[str] = []
    try:
        dongs = sources.dongs.dongs()
    except Missing as exc:
        raise RecommendUnavailable([exc.reason]) from None
    items = [Scored(d) for d in dongs]
    housing = conditions["housingType"]

    rent_ok = True
    insufficient = 0
    for item in items:
        try:
            stat = sources.rent.stat(item.dong, housing)
        except Missing as exc:
            missing.append(exc.reason)
            rent_ok = False
            break
        if stat is None or stat.samples < MIN_RENT_SAMPLES or stat.avg_deposit is None or (housing == "monthly" and stat.avg_monthly is None):
            insufficient += 1
            continue
        item.rent, item.budget = stat, budget_score(conditions, stat)
        item.components["budget"] = item.budget[0]
    if rent_ok:
        # 예산 근거가 없는 동네는 다른 동네와 같은 기준으로 비교할 수 없으므로 추천 후보에서 뺀다.
        items = [i for i in items if "budget" in i.components]

    for item in items:
        try:
            hit = sources.stations.nearest(item.dong.center)
        except Missing as exc:
            missing.append(exc.reason)
            break
        if hit is not None:
            item.station = hit
            item.components["station"] = station_score(hit.distance_m)

    # 직장·학교 위치(FR-006): 모든 후보 동네에 같은 기준으로 직선거리를 계산한다(근사 후보 선별 전).
    work = (conditions.get("workLocation") or "").strip()
    if work and sources.locator is not None:
        place = None
        try:
            place = sources.locator(work)
        except Missing as exc:
            missing.append(exc.reason)
        else:
            if place is None:
                missing.append("WORKPLACE_NOT_FOUND")
        if place is not None:
            for item in items:
                distance = straight_distance_m(item.dong.center, place.center)
                item.workplace = (place, distance)
                item.components["workplace"] = workplace_score(distance)

    common = _common(items)
    if not items or not common:
        raise RecommendUnavailable(sorted(set(missing)) or ["NO_SCORABLE_DONGS"])
    for item in items:
        item.total = _total(item, common)
    items.sort(key=lambda i: (-round(i.total, 9), i.station.distance_m if i.station else math.inf, i.dong.code))

    wanted = [c for c in conditions["facilities"] if c in FACILITY_LABELS]
    facility_missing = None
    for item in items[:CANDIDATES]:
        values = []
        for code in wanted:
            if code == "subway-area":
                if "station" in item.components:
                    values.append(item.components["station"])
                continue
            if facility_missing:
                continue
            try:
                hit = sources.facilities.search(code, item.dong.center)
            except Missing as exc:
                facility_missing = exc.reason
                continue
            item.facilities[code] = hit
            values.append(facility_score(hit))
        if values:
            item.facility_value = sum(values) / len(values)
            item.components["facilities"] = item.facility_value
    if facility_missing:
        missing.append(facility_missing)
        # 일부 동네만 시설 점수를 가지면 같은 기준으로 비교할 수 없으므로 시설 구성요소를 모두 뺀다(역세권 값 포함).
        for item in items[:CANDIDATES]:
            item.facilities, item.facility_value = {}, None
            item.components.pop("facilities", None)
    pool = items[:CANDIDATES]
    common = _common(pool)
    for item in pool:
        item.total, item.used = _total(item, common), set(common)
    top = sorted(items[:CANDIDATES], key=lambda i: (-round(i.total, 9), i.station.distance_m if i.station else math.inf, i.dong.code))[:limit]
    missing = sorted(set(missing))
    return {
        "items": top, "missing": missing, "excludedInsufficientRent": insufficient if rent_ok else None,
        # 시설 검색을 상위 후보에만 했다면 그 밖의 동네는 시설을 반영하지 않은 점수로 걸러졌으므로 근사 추천이다.
        "approximate": bool([c for c in wanted if c != "subway-area"]) and "facilities" in common and len(items) > CANDIDATES,
        "componentsUsed": sorted(common),
        "complete": not missing and bool(top) and all({"budget", "station"} <= set(i.components) for i in top)
        and (not work or sources.locator is None or all("workplace" in i.components for i in top))
        and (not [c for c in wanted if c != "subway-area"] or all("facilities" in i.components for i in top)),
    }


# ── 응답 형식 ──
MISSING_NOTES = {
    "RENT_NOT_INTEGRATED": "전월세 실거래 자료(법정동↔행정동 연계 포함)가 아직 연결되지 않아 예산 적합도를 반영하지 못했어요.",
    "RENT_NOT_COLLECTED": "전월세 실거래 통계가 아직 수집되지 않아 예산 적합도를 반영하지 못했어요.",
    "RENT_MAPPING_UNAVAILABLE": "법정동↔행정동 공식 연계 자료가 없어 전월세 통계를 행정동에 연결하지 못했어요.",
    "STATIONS_NOT_COLLECTED": "도시철도역 자료가 아직 없어 역 거리를 반영하지 못했어요.",
    "FACILITIES_UNAVAILABLE": "생활시설 검색(카카오)을 지금 쓸 수 없어 선호 시설을 반영하지 못했어요.",
    "FACILITY_CODE_UNSUPPORTED": "일부 선호 시설은 검색할 수 없어 반영하지 못했어요.",
    "ADMIN_DONGS_NOT_COLLECTED": "행정동 목록·대표 좌표가 아직 없어 추천할 수 없어요.",
    "WORKPLACE_NOT_FOUND": "직장·학교 위치를 역·행정동·학교 이름에서 찾지 못해 거리를 반영하지 못했어요(예: 서면역, 부산진구 부전1동).",
    "WORKPLACE_GEOCODER_UNAVAILABLE": "직장·학교 위치를 역·행정동·학교 이름에서 찾지 못했고 주소 변환을 지금 쓸 수 없어 거리를 반영하지 못했어요.",
    "WORKPLACE_LOOKUP_FAILED": "직장·학교 위치 확인 중 오류가 나 거리를 반영하지 못했어요.",
}
COMPONENT_LABELS = {"budget": "예산", "station": "역 거리", "facilities": "선호 시설", "workplace": "직장·학교 거리"}
APPROXIMATE_NOTE = "선호 시설은 예산·역 점수 상위 후보 일부에서만 검색했어요(근사 추천)."
WORKPLACE_NOTE = "직장·학교 위치는 추천 점수에 반영하지 않았어요."
WORKPLACE_DISTANCE_NOTE = "직장·학교까지는 행정동 대표 지점에서 잰 직선거리예요. 실제 통근·이동 시간이 아니에요."



def _rent_text(stat: RentStat) -> str:
    if stat.housing_type == "monthly":
        return f"아파트 월세 평균 보증금 {stat.avg_deposit:,}만원·월세 {stat.avg_monthly:,}만원(표본 {stat.samples}건)"
    return f"아파트 전세 평균 {stat.avg_deposit:,}만원(표본 {stat.samples}건)"


def reason(item: Scored, missing: list[str]) -> str:
    """점수와 근거 값으로 만든 결정론적 추천 이유(1문장 이상). 직선거리·검색 결과 기준임을 밝힌다."""
    parts: list[tuple[float, str]] = []
    if item.budget:
        score, ratio = item.budget
        verdict = "예산 안이에요" if ratio <= 1 else f"예산보다 약 {round((ratio - 1) * 100)}% 높아요"
        parts.append((WEIGHTS["budget"] * score, f"{_rent_text(item.rent)}이 {verdict}"))
    if item.station:
        parts.append((WEIGHTS["station"] * item.components["station"],
                      f"가장 가까운 {item.station.name}({item.station.line})까지 {format_distance(item.station.distance_m)}예요"))
    if item.workplace:
        place, distance = item.workplace
        parts.append((WEIGHTS["workplace"] * item.components.get("workplace", 0),
                      f"{place.label}까지 {format_distance(distance)}예요"))
    if item.facilities:
        counts = ", ".join(f"{FACILITY_LABELS[c]} {h.count}곳{' 이상' if h.at_least else ''}" for c, h in item.facilities.items())
        parts.append((WEIGHTS["facilities"] * (item.facility_value or 0), f"반경 1km 검색 결과 {counts}이 있어요"))
    parts.sort(key=lambda p: -p[0])
    used = [COMPONENT_LABELS[k] for k in ("budget", "station", "workplace", "facilities") if k in (item.used or item.components)]
    text = (f"{item.dong.district} {item.dong.name}은(는) 반영한 조건({', '.join(used)}) 기준 점수 {round(item.total * 100)}점이에요. "
            + " ".join(f"{t}." for _, t in parts))
    notes = [MISSING_NOTES[m] for m in missing if m in MISSING_NOTES]
    return (text + (" " + " ".join(notes) if notes else "")).strip()


def item_json(item: Scored, missing: list[str], rank: int | None = None) -> dict:
    body = {
        "id": item.dong.code, "name": item.dong.name, "district": item.dong.district,
        "center": {"lat": item.dong.center.lat, "lng": item.dong.center.lng},
        "rent": None if item.rent is None else {
            "avgMonthly": item.rent.avg_monthly, "avgDeposit": item.rent.avg_deposit, "housingType": item.rent.housing_type,
            "samples": item.rent.samples, "period": item.rent.period,
            # 부분 통계 표시(팀 합의 전 확장): 행정동을 확정하지 못한 거래가 있으면 complete=false와 그 거래 수
            "complete": item.rent.complete, "unlinkedTransactions": item.rent.unlinked,
        },
        "station": None if item.station is None else {
            "name": item.station.name, "line": item.station.line, "distanceM": round(item.station.distance_m),
            "center": {"lat": item.station.center.lat, "lng": item.station.center.lng},
        },
        "facilityCounts": {c: h.count for c, h in item.facilities.items()} or None,
        "facilityCountsAtLeast": {c: h.at_least for c, h in item.facilities.items()} or None,
        "facilities": [
            {"code": c, "name": name, "distanceM": round(d), "center": {"lat": p.lat, "lng": p.lng}}
            for c, h in item.facilities.items() for name, d, p in h.places[:5]
        ] or None,
        "score": {"total": round(item.total, 4), "components": {k: round(v, 4) for k, v in item.components.items()}},
        # 직선거리(실제 통근 시간 아님). 팀 합의 전 확장 필드
        "workplace": None if item.workplace is None else {"label": item.workplace[0].label, "distanceM": round(item.workplace[1])},
    }
    if rank is not None:
        body |= {"rank": rank, "reason": reason(item, missing)}
    return body


def source_ids(items: list[Scored]) -> list[str]:
    ids = {i.dong.source_id for i in items}
    ids |= {i.rent.source_id for i in items if i.rent} | {i.station.source_id for i in items if i.station}
    ids |= {h.source_id for i in items for h in i.facilities.values()}
    return sorted(ids)


def compare(ids: list[str], conditions: dict | None, sources: Sources) -> dict:
    """선택한 동네 2~3곳의 전세·월세 평균(표본 수·기간), 최근접 역 직선거리, 선호 시설 검색 결과 수. 자료가 없으면 null."""
    try:
        by_code = {d.code: d for d in sources.dongs.dongs()}
    except Missing as exc:
        raise RecommendUnavailable([exc.reason]) from None
    if any(i not in by_code for i in ids):
        raise KeyError("dong")
    missing: list[str] = []
    out = []
    for code in ids:
        item = Scored(by_code[code])
        rents = {}
        for housing in ("monthly", "jeonse"):
            try:
                rents[housing] = sources.rent.stat(item.dong, housing)
            except Missing as exc:
                missing.append(exc.reason)
                break
        try:
            item.station = sources.stations.nearest(item.dong.center)
        except Missing as exc:
            missing.append(exc.reason)
        for code_f in (conditions or {}).get("facilities", []):
            if code_f == "subway-area" or code_f not in FACILITY_LABELS:
                continue
            try:
                item.facilities[code_f] = sources.facilities.search(code_f, item.dong.center)
            except Missing as exc:
                missing.append(exc.reason)
                break
        body = item_json(item, [])
        monthly, jeonse = rents.get("monthly"), rents.get("jeonse")
        body["rent"] = None if not (monthly or jeonse) else {
            "avgMonthly": monthly.avg_monthly if monthly else None, "avgDeposit": monthly.avg_deposit if monthly else None,
            "monthlySamples": monthly.samples if monthly else 0, "jeonseAvgDeposit": jeonse.avg_deposit if jeonse else None,
            "jeonseSamples": jeonse.samples if jeonse else 0, "period": (monthly or jeonse).period,
            # 부분 통계(팀 합의 전 확장): 행정동을 확정하지 못한 거래가 있으면 false
            "complete": all(r.complete for r in (monthly, jeonse) if r),
            "unlinkedTransactions": max((r.unlinked for r in (monthly, jeonse) if r and r.unlinked is not None), default=None),
        }
        body["sourceIds"] = sorted({item.dong.source_id} | ({item.station.source_id} if item.station else set())
                                   | {s.source_id for s in (monthly, jeonse) if s} | {h.source_id for h in item.facilities.values()})
        out.append(body)
    return {"items": out, "missing": sorted(set(missing))}
