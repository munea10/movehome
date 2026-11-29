"""COMP-07 SchoolInfoService: 동네·주소 → 위치 → 반경 안 운영 초·중·고(FR-015·016).

- 위치는 검증된 자료에서만 찾는다: ① 도시철도역 이름(DATA-03, 좌표가 확인된 역) ② 학교 이름(좌표가 검증된 학교) ③ 행정동 이름(대표 좌표가 있는 행정동)
  ④ 카카오 주소 변환(DATA-06, 켜져 있을 때만). 어느 것도 쓸 수 없으면 임의 좌표를 쓰지 않고 '주소 변환 불가'로 안내한다.
- 학교 좌표는 전국초중등학교위치표준데이터로 검증된 것만 쓴다. 개교 예정·좌표 없음·연결 뒤 주소가 바뀐 좌표·재검토(COORDINATE_JUMP) 좌표는 뺀다.
- 거리는 직선거리(Haversine)이며 반경 판정은 반올림 전 값으로 한다. 학교 순위·배정 가능 여부는 판단하지 않는다.
"""
import math
import re
from dataclasses import dataclass
from datetime import date

import psycopg

from app.collectors.school_locations import name_key
from app.map_service import InvalidMapInput, LatLng, MapError, MapService, clean_query, straight_distance_m, valid_point
from app.repositories import SchoolRepository

K12 = ["elementary", "middle", "high"]
RADII = (2000, 5000)
SCHOOL_SOURCE, LOCATION_SOURCE, STATION_SOURCE, MAP_SOURCE = "DATA-05", "DATA-05-LOC", "DATA-03", "DATA-06"
STATION_SPREAD_M = 500  # 같은 이름의 역 좌표가 이보다 멀리 흩어져 있으면(동명 다른 역) 위치로 쓰지 않는다.


class SchoolDataUnavailable(Exception):
    """학교 기본정보나 학교 좌표를 아직 수집하지 않았다(결과 없음과 구분)."""


class GeocoderUnavailable(Exception):
    """검증된 자료에서 위치를 찾지 못했고 주소 변환(카카오)도 쓸 수 없다. 임의 좌표를 쓰지 않는다."""


@dataclass(frozen=True)
class Location:
    label: str
    center: LatLng
    kind: str  # station | school | dong | address


def _has_column(conn: psycopg.Connection, table: str, column: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s",
        (table, column),
    ).fetchone() is not None


def _station(conn: psycopg.Connection, text: str) -> Location | None:
    """역 이름(끝의 '역'은 있어도 없어도 됨). DATA-03 통합 뒤 좌표 검증 상태(coord_status) 열이 있으면 verified만 쓴다."""
    base = re.sub(r"역$", "", text)
    if not base:
        return None
    verified = " AND coord_status = 'verified'" if _has_column(conn, "subway_stations", "coord_status") else ""
    rows = conn.execute(
        f"""SELECT name, lat, lng FROM subway_stations
            WHERE regexp_replace(name, '역$', '') = %s AND lat IS NOT NULL{verified} ORDER BY id""",
        (base,),
    ).fetchall()
    if not rows:
        return None
    points = [LatLng(r["lat"], r["lng"]) for r in rows]
    if any(straight_distance_m(points[0], p) > STATION_SPREAD_M for p in points[1:]):
        return None  # 같은 이름의 서로 다른 역: 하나로 정하지 않는다.
    return Location(f"{base}역", points[0], "station")


def _school(conn: psycopg.Connection, text: str, today: date) -> Location | None:
    rows = [r for r in conn.execute(
        """SELECT name, lat, lng FROM schools WHERE withdrawn_at IS NULL AND lat IS NOT NULL AND location_address = address
             AND location_source_id = 'DATA-05-LOC'
             AND location_review IS NULL AND (founded_on IS NULL OR founded_on <= %s)""",
        (today,),
    ).fetchall() if name_key(r["name"]) == name_key(text)]
    if len(rows) != 1:
        return None  # 동명 학교가 여럿이면 하나로 정하지 않는다.
    return Location(rows[0]["name"], LatLng(rows[0]["lat"], rows[0]["lng"]), "school")


def _dong(conn: psycopg.Connection, text: str) -> Location | None:
    rows = conn.execute(
        """SELECT a.name, d.name AS district, a.lat, a.lng FROM admin_dongs a JOIN districts d ON d.code = a.district_code
           WHERE a.lat IS NOT NULL AND (a.name = %s OR d.name || ' ' || a.name = %s)""",
        (text, text),
    ).fetchall()
    if len(rows) != 1:
        return None
    return Location(f"{rows[0]['district']} {rows[0]['name']}", LatLng(rows[0]["lat"], rows[0]["lng"]), "dong")


def resolve_location(conn: psycopg.Connection, map_service: MapService, query: object, today: date) -> Location | None:
    """찾지 못하면 None(locationFound=false). 검증 자료에도 없고 주소 변환도 못 쓰면 GeocoderUnavailable. 입력 오류는 InvalidMapInput."""
    text = clean_query(query)
    for finder in (lambda: _station(conn, text), lambda: _school(conn, text, today), lambda: _dong(conn, text)):
        found = finder()
        if found is not None:
            return found
    if not map_service.available:
        raise GeocoderUnavailable()
    try:
        found = map_service.geocode(text)
    except MapError as exc:
        if exc.code in ("MAP_DISABLED", "MAP_NOT_CONFIGURED", "MAP_BLOCKED"):
            raise GeocoderUnavailable() from None
        raise  # 시간 초과·장애·쿼터 등은 지도 서비스 오류(503 MAP_UNAVAILABLE)
    return None if found is None else Location(found.label, found.center, "address")


def _sources(conn: psycopg.Connection, ids: list[str]) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, agency, url, base_date FROM data_sources WHERE id = ANY(%s) AND url IS NOT NULL ORDER BY id", (ids,)
    ).fetchall()
    return [{"title": r["name"], "provider": r["agency"], "url": r["url"],
             "baseDate": r["base_date"].isoformat() if r["base_date"] else None} for r in rows]


def _coverage(conn: psycopg.Connection, today: date) -> dict:
    """부산 전체 초·중·고(개교 예정 제외) 중 반경 조회에 나올 수 없는 학교 수. 화면이 '위치 미확인 학교가 있을 수 있음'을 안내한다."""
    row = conn.execute(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE address IS NULL) AS address_missing,
                  count(*) FILTER (WHERE lat IS NULL OR location_address IS DISTINCT FROM address
                      OR location_source_id IS DISTINCT FROM 'DATA-05-LOC' OR location_review IS NOT NULL) AS unlocated
           FROM schools WHERE withdrawn_at IS NULL AND level = ANY(%s) AND (founded_on IS NULL OR founded_on <= %s)""",
        (K12, today),
    ).fetchone()
    return {"schoolsTotal": row["total"], "unlocatedSchools": row["unlocated"], "addressMissing": row["address_missing"]}


def search(conn: psycopg.Connection, map_service: MapService, query: object, radius_m: int, today: date) -> dict:
    """POST /api/schools/search 응답(계약 초안 형식 + coverage)."""
    if radius_m not in RADII:
        raise InvalidMapInput("radius")
    collected = {r["id"] for r in conn.execute(
        "SELECT id FROM data_sources WHERE id = ANY(%s) AND collected_at IS NOT NULL", ([SCHOOL_SOURCE, LOCATION_SOURCE],)
    ).fetchall()}
    if collected != {SCHOOL_SOURCE, LOCATION_SOURCE}:
        raise SchoolDataUnavailable()
    location = resolve_location(conn, map_service, query, today)
    used = [SCHOOL_SOURCE, LOCATION_SOURCE]
    if location is None:
        return {"locationFound": False, "location": None, "radiusM": radius_m, "schools": [], "sources": _sources(conn, used),
                "coverage": _coverage(conn, today)}
    if location.kind == "station":
        used.append(STATION_SOURCE)
    elif location.kind == "address":
        used.append(MAP_SOURCE)
    center = valid_point(location.center.lat, location.center.lng)
    rows = SchoolRepository(conn).near(center.lat, center.lng, radius_m, today=today, levels=K12)
    schools = [{
        "id": r["id"], "name": r["name"], "level": r["level"], "address": r["address"],
        "establishmentType": r["establishment_type"], "coeducation": r["coeducation"], "website": r["website"],
        "distanceM": min(r["distance_m"], radius_m), "center": {"lat": r["lat"], "lng": r["lng"]},
    } for r in rows if not r["location_review_pending"] and math.isfinite(r["lat"])]
    return {"locationFound": True, "location": {"label": location.label, "center": {"lat": center.lat, "lng": center.lng}},
            "radiusM": radius_m, "schools": schools, "sources": _sources(conn, used), "coverage": _coverage(conn, today)}
