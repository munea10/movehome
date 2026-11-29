"""MapService(COMP-10, DATA-06): 카카오 로컬 REST API 주소 → 좌표 변환과 카테고리 장소 검색.

공식 확인(2026-11-28, developers.kakao.com 카카오맵 REST API·쿼터·운영정책)
- 주소 검색 GET https://dapi.kakao.com/v2/local/search/address.json (query, page 1~45, size 1~30). x=경도, y=위도(WGS84).
- 카테고리 검색 GET https://dapi.kakao.com/v2/local/search/category.json (category_group_code, x, y, radius 0~20000m,
  page 1~45, size 1~15, sort=distance|accuracy). distance(m)는 x·y를 보낼 때만 오며 직선거리다.
- 인증: 머리글 Authorization: KakaoAK {REST API 키}. REST 키는 서버에서만 쓰고 프론트에 보내지 않는다.
- 쿼터: API별 무료 일일 100,000건, 무료 쿼터는 계정의 첫 번째 활성화 앱에만 있고 초과분은 유료(카테고리 검색 2원/건).
  초과하면 HTTP 400·code -10(유료 한도 초과 -11). 그래서 서버 자체 일일 상한(KAKAO_DAILY_CALL_LIMIT)을 먼저 적용한다.
- 운영정책 제5조 제20호: 사용자 환경 개선 목적 외의 캐시, 캐시 후 최신 데이터로 유지하지 않는 행위 금지.
  제30호: 사전 승낙 없는 복사·복제·데이터베이스화 금지. → 결과는 서버 메모리에만 최대 24시간(NFR-009) 두고 DB·파일·로그에 남기지 않는다.

거리: 모든 거리는 두 좌표 사이의 직선거리(Haversine)이며 도보·대중교통 실제 이동 거리가 아니다.
시설 수: 카카오 검색 결과(최대 45쪽 × 15건, 요청한 결과 상한까지)만 센다. 실제 전체 시설 수로 단정하지 않는다.
주소·검색어는 개인정보일 수 있어 로그·오류에 넣지 않는다.
"""
import http.client
import json
import logging
import math
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from pydantic import SecretStr

from .schemas import DISTRICTS

logger = logging.getLogger("movehome.map")

BASE_URL = "https://dapi.kakao.com"
ADDRESS_PATH = "/v2/local/search/address.json"
CATEGORY_PATH = "/v2/local/search/category.json"
KEYWORD_PATH = "/v2/local/search/keyword.json"  # 키워드로 장소 검색(같은 page 1~45·size 1~15·radius·sort)
KST = timezone(timedelta(hours=9))
MAX_BODY = 2 * 1024 * 1024
EARTH_RADIUS_M = 6_371_008.8  # 평균 지구 반지름(IUGG). 적도 1° ≈ 111,195 m
MAX_RADIUS_M = 20_000
CATEGORY_PAGE_SIZE = 15
CATEGORY_MAX_PAGES = 45
QUERY_MAX = 100
PLACE_NAME_MAX = 200

# 공식 category_group_code(카카오맵 REST API 문서)
CATEGORY_CODES = {
    "MT1": "대형마트", "CS2": "편의점", "PS3": "어린이집, 유치원", "SC4": "학교", "AC5": "학원", "PK6": "주차장", "OL7": "주유소, 충전소",
    "SW8": "지하철역", "BK9": "은행", "CT1": "문화시설", "AG2": "중개업소", "PO3": "공공기관", "AT4": "관광명소", "AD5": "숙박",
    "FD6": "음식점", "CE7": "카페", "HP8": "병원", "PM9": "약국",
}
# 생활 조건 선호 시설 코드(API 계약 임시 코드) → 카카오 카테고리. 공원·도서관·체육시설은 카테고리 코드가 없어 None(키워드 검색은 범위 밖).
FACILITY_CATEGORIES: dict[str, str | None] = {
    "subway-area": "SW8", "mart": "MT1", "convenience-store": "CS2", "hospital": "HP8", "cafe": "CE7",
    "park": None, "library": None, "gym": None,
}

@dataclass(frozen=True)
class KeywordSpec:
    """카테고리 코드가 없는 선호 시설의 키워드 검색. 결과의 category_name 단계 중 하나에 tokens가 들어 있는 장소만 받는다
    (이름에 '공원'이 들어간 식당·주차장 등을 거른다). 분류명은 2026-11-28 실제 응답으로 확인했다:
    공원 '여행 > 공원 > 도시근린공원', 도서관 '교육,학문 > 학습시설 > 도서관 > 작은도서관', 체육시설 '스포츠,레저 > 스포츠시설 > 헬스클럽'."""
    query: str
    tokens: tuple[str, ...]


FACILITY_KEYWORDS: dict[str, KeywordSpec] = {
    "park": KeywordSpec("공원", ("공원",)),
    "library": KeywordSpec("도서관", ("도서관",)),
    # 카카오 분류명에 '체육시설' 단계가 없고 '스포츠시설'이 쓰인다(실제 응답 15건 모두 '스포츠,레저 > 스포츠시설 …').
    "gym": KeywordSpec("체육시설", ("스포츠시설",)),
}

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁤﻿]")
_PLACE_ID = re.compile(r"[0-9]{1,20}")


class MapError(Exception):
    """지도·장소 조회 실패. code는 고정 코드이며 인증키·주소·응답 원문을 담지 않는다."""

    RETRYABLE = frozenset({"MAP_TIMEOUT", "MAP_UNAVAILABLE"})

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code

    @property
    def retryable(self) -> bool:
        return self.code in self.RETRYABLE


class InvalidMapInput(ValueError):
    """좌표·반경·검색어·카테고리 입력 오류(400 INVALID_INPUT 대상). 입력 값은 담지 않는다."""


@dataclass(frozen=True)
class LatLng:
    lat: float
    lng: float


def valid_point(lat: object, lng: object) -> LatLng:
    """WGS84 위경도. 대한민국 범위(DB 제약과 같은 위도 33~39, 경도 124~132)만 받는다. bool·NaN·무한대는 거부한다."""
    for value in (lat, lng):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise InvalidMapInput("point")
    if not (33 <= lat <= 39 and 124 <= lng <= 132):
        raise InvalidMapInput("point")
    return LatLng(float(lat), float(lng))


def valid_radius(radius_m: object) -> int:
    if isinstance(radius_m, bool) or not isinstance(radius_m, int) or not 1 <= radius_m <= MAX_RADIUS_M:
        raise InvalidMapInput("radius")
    return radius_m


def clean_query(query: object) -> str:
    if not isinstance(query, str):
        raise InvalidMapInput("query")
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", query)).strip()
    if not text or len(text) > QUERY_MAX or _CONTROL.search(text):
        raise InvalidMapInput("query")
    return text


def straight_distance_m(a: LatLng, b: LatLng) -> float:
    """두 좌표 사이의 직선거리(m, Haversine). 실제 이동 거리가 아니다."""
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def format_distance(meters: float) -> str:
    """화면용 직선거리 문구. 1 km 미만은 10 m 단위, 이상은 0.1 km 단위(예: '직선 850m', '직선 1.2km')."""
    if isinstance(meters, bool) or not isinstance(meters, (int, float)) or not math.isfinite(meters) or meters < 0:
        raise ValueError("distance")
    if meters < 995:
        return f"직선 {int(round(meters, -1))}m"
    return f"직선 {meters / 1000:.1f}km"


# ── 메모리 캐시와 일일 호출 상한 ──
class TtlCache:
    """프로세스 메모리 전용 LRU+TTL 캐시. 디스크·DB에 쓰지 않으며 서버를 다시 시작하면 사라진다. ttl 0 또는 크기 0이면 쓰지 않는다."""

    def __init__(self, ttl_s: float, max_entries: int, clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl_s
        self._max = max_entries
        self._clock = clock
        self._items: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._ttl > 0 and self._max > 0

    def get(self, key: tuple) -> dict | None:
        if not self.enabled:
            return None
        with self._lock:
            found = self._items.get(key)
            if found is None:
                return None
            if self._clock() >= found[0]:
                del self._items[key]  # 만료된 결과는 쓰지 않고 지운다(최신 데이터 유지).
                return None
            self._items.move_to_end(key)
            return found[1]

    def put(self, key: tuple, value: dict) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._items[key] = (self._clock() + self._ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            now = self._clock()
            for key in [k for k, (expires, _) in self._items.items() if now >= expires]:
                del self._items[key]
            return len(self._items)


class DailyLimit:
    """KST 날짜별 요청 수 상한(이 프로세스 기준, 재시도 포함). 상한에 닿으면 카카오에 보내지 않는다."""

    def __init__(self, limit: int, now: Callable[[], datetime] = lambda: datetime.now(KST)):
        self._limit = limit
        self._now = now
        self._day = None
        self._used = 0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            today = self._now().astimezone(KST).date()
            if today != self._day:
                self._day, self._used = today, 0
            if self._used >= self._limit:
                raise MapError("MAP_LOCAL_LIMIT")
            self._used += 1

    @property
    def used(self) -> int:
        with self._lock:
            return self._used if self._day == self._now().astimezone(KST).date() else 0


class DbDailyLimit:
    """여러 워커·재시작에도 같은 한도를 쓰는 PostgreSQL 공통 일일 상한(app/quota.py). 재시도마다 acquire()한다.
    한도를 넘거나 카운터를 기록할 수 없으면(DB 장애) 카카오에 보내지 않는다. 제공자·날짜·건수만 저장한다."""

    def __init__(self, db, limit: int, *, provider: str = "kakao_local", synthetic: bool = False):
        from app.quota import DailyCallQuota
        self._quota = DailyCallQuota(db, provider, limit, synthetic=synthetic)

    def acquire(self) -> None:
        from app.quota import QuotaExceeded, QuotaUnavailable
        try:
            self._quota.acquire()
        except QuotaExceeded:
            raise MapError("MAP_LOCAL_LIMIT") from None
        except QuotaUnavailable:
            raise MapError("MAP_LIMIT_UNAVAILABLE") from None

    @property
    def used(self) -> int:
        try:
            return self._quota.used_today()
        except Exception:  # noqa: BLE001 - 표시용
            return 0


def _limiter(settings, db):
    """앱(create_app)은 항상 db를 넘긴다: DB가 설정돼 있으면 여러 워커 공통 상한, 없으면 0(보내지 않음).
    프로세스 단위 상한(DailyLimit)은 db 없이 단독으로 쓰는 경우(단위 시험 등)에만 남는다."""
    if db is None:
        return DailyLimit(settings.kakao_daily_call_limit)
    return DbDailyLimit(db, settings.kakao_daily_call_limit) if db.configured else DailyLimit(0)


# ── 전송 ──
# (url, headers, timeout_s) → (HTTP 상태, 본문). 테스트는 가짜 함수를 넣는다(실제 카카오를 부르지 않는다).
Transport = Callable[[str, dict[str, str], float], tuple[int, bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 인증 머리글이 다른 주소로 전달되지 않게 한다.


def urllib_transport(url: str, headers: dict[str, str], timeout_s: float) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(request, timeout=timeout_s) as response:
            return response.status, response.read(MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(64 * 1024)
        except (OSError, http.client.HTTPException):
            body = b""
        finally:
            exc.close()
        return exc.code, body


class KakaoLocalClient:
    def __init__(
        self, rest_api_key: SecretStr, *, transport: Transport = urllib_transport, base_url: str = BASE_URL, timeout_s: float = 15,
        retries: int = 1, cache: TtlCache | None = None, daily_limit: DailyLimit | None = None,
    ):
        key = rest_api_key.get_secret_value().strip()
        if not key or not key.isascii() or any(c.isspace() or not c.isprintable() for c in key) or len(key) > 200:
            raise MapError("MAP_NOT_CONFIGURED")
        self._auth = f"KakaoAK {key}"
        self._transport = transport
        self._base_url = base_url
        self._timeout_s = timeout_s
        self._retries = retries
        # 빈 캐시는 len() == 0이라 거짓으로 평가되므로 `or`를 쓰지 않는다.
        self._cache = cache if cache is not None else TtlCache(0, 0)
        self._limit = daily_limit if daily_limit is not None else DailyLimit(0)

    def __repr__(self) -> str:
        return "KakaoLocalClient()"

    def get(self, path: str, params: dict[str, str | int]) -> dict:
        """같은 요청은 캐시(유효 기간 안)에서 돌려준다. 실패 결과는 캐시하지 않는다. NFR-002: 시간 초과·서버 오류만 1회 재시도."""
        key = (path, tuple(sorted((k, str(v)) for k, v in params.items())))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        url = f"{self._base_url}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(self._retries + 1):
            self._limit.acquire()
            try:
                body = self._once(url, path)
                self._check_page(body, params)
            except MapError as exc:
                logger.warning("map_call_failed path=%s attempt=%d code=%s", path, attempt + 1, exc.code)
                if not exc.retryable or attempt == self._retries:
                    raise
                continue
            self._cache.put(key, body)
            return body
        raise AssertionError("unreachable")

    @staticmethod
    def _check_page(body: dict, params: dict[str, str | int]) -> None:
        meta = body["meta"]
        size = int(params.get("size", 15))
        offset = (int(params.get("page", 1)) - 1) * size
        count = len(body["documents"])
        remaining = max(0, meta["pageable_count"] - offset)
        if count > min(size, remaining) or (meta["is_end"] and count != remaining) or (not meta["is_end"] and (not count or count >= remaining)):
            raise MapError("MAP_BAD_RESPONSE")

    def _once(self, url: str, path: str = "") -> dict:
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        failure: MapError
        try:
            status, raw = self._transport(url, headers, self._timeout_s)
        except TimeoutError:
            failure = MapError("MAP_TIMEOUT")
        except urllib.error.URLError as exc:
            failure = MapError("MAP_TIMEOUT" if isinstance(exc.reason, TimeoutError) else "MAP_UNAVAILABLE")
        except (http.client.HTTPException, OSError):
            failure = MapError("MAP_UNAVAILABLE")
        else:
            return self._parse(status, raw, path)
        raise failure  # except 블록 밖에서 던져 원래 예외(URL·머리글이 들어 있을 수 있음)를 연결하지 않는다.

    @staticmethod
    def _parse(status: int, raw: bytes, path: str = "") -> dict:
        body: object = None
        if len(raw) <= MAX_BODY:
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
        if status == 200:
            # 정상 응답으로 돌려주기(=캐시하기) 전에 전체 구조를 확인한다(독립 검증 M2: documents:[null]이 캐시되던 결함).
            if not isinstance(body, dict) or not isinstance(body.get("meta"), dict) or not isinstance(body.get("documents"), list):
                raise MapError("MAP_BAD_RESPONSE")
            meta = body["meta"]
            counts_ok = all(_is_count(meta.get(k)) for k in ("total_count", "pageable_count"))
            if not counts_ok or not isinstance(meta.get("is_end"), bool) or not all(isinstance(d, dict) for d in body["documents"]):
                raise MapError("MAP_BAD_RESPONSE")
            # 4차 독립 검증: 메타의 논리 관계와 문서 내용까지 확인한다(노출 가능 건수 > 전체 건수, 한 쪽 최대 30건 초과는 모순).
            if meta["pageable_count"] > meta["total_count"] or len(body["documents"]) > 30:
                raise MapError("MAP_BAD_RESPONSE")
            if not all(_valid_document(path, d) for d in body["documents"]):
                raise MapError("MAP_BAD_RESPONSE")
            return body
        code = body.get("code") if isinstance(body, dict) else None
        text = " ".join(str(body.get(k, "")) for k in ("msg", "message")) if isinstance(body, dict) else ""
        if status == 429 or code in (-10, -11) or "limit has been exceeded" in text.lower():
            raise MapError("MAP_QUOTA_EXCEEDED")
        if status == 401:
            raise MapError("MAP_AUTH_FAILED")
        if status == 403:
            # 카카오맵 사용 설정 꺼짐(-3)·권한 없음·제재 등. 사용 설정과 키 종류를 확인해야 한다.
            raise MapError("MAP_NOT_ENABLED")
        if status >= 500:
            raise MapError("MAP_UNAVAILABLE")
        raise MapError("MAP_BAD_REQUEST")


# ── 서비스 ──
@dataclass(frozen=True)
class GeocodeResult:
    label: str  # 카카오가 돌려준 주소 이름(입력 문구가 아님)
    center: LatLng
    district: str | None  # 부산 구·군 이름(카카오 region_2depth_name이 16개 구·군 중 하나일 때만)
    legal_dong_code: str | None  # b_code(법정동 코드). 없으면 None
    candidate_count: int  # 같은 질의로 찾은 부산 주소 후보 수(1보다 크면 첫 후보를 썼다는 뜻)


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    category_code: str
    category_name: str | None
    address: str | None
    road_address: str | None
    phone: str | None
    center: LatLng
    distance_m: int  # 검색 중심에서의 직선거리(m, 반올림)
    place_url: str | None


@dataclass(frozen=True)
class NearbyResult:
    center: LatLng
    radius_m: int
    places: list[Place]
    reported_total: int | None  # 카카오 meta.total_count(검색 결과 기준, 실제 시설 전체 수가 아님)
    complete: bool  # 카카오 결과 전체를 빠짐·중복·불일치 없이 받았을 때만 True(키워드 검색은 항상 False)
    quality: dict  # 받은 문서·고유·중복·형식 불량·다른 분류·반경 밖·결과 제한·쪽 간 메타 변화·노출 한도
    category_code: str | None = None
    keyword: str | None = None
    distance_kind: str = "straight_line"
    count_basis: str = "kakao_search_results"
    notes: list[str] = field(default_factory=list)


def _coordinate_text(value: object, low: float, high: float) -> bool:
    """카카오 좌표는 문자열 숫자다. 숫자로 읽히고 유한하며 대한민국 범위 안이어야 한다."""
    if not isinstance(value, str):
        return False
    try:
        number = float(value)
    except ValueError:
        return False
    return math.isfinite(number) and low <= number <= high


def _valid_document(path: str, doc: dict) -> bool:
    """캐시 전에 문서 하나를 확인한다. 좌표(x 경도·y 위도)는 모든 경로에서 필수, 장소 검색은 ID·이름, 주소 검색은 주소 이름이 필수."""
    if not (_coordinate_text(doc.get("x"), 124, 132) and _coordinate_text(doc.get("y"), 33, 39)):
        return False
    if path in (CATEGORY_PATH, KEYWORD_PATH):
        place_id, name = doc.get("id"), doc.get("place_name")
        return isinstance(place_id, str) and bool(_PLACE_ID.fullmatch(place_id)) and _has_visible_text(_place_name(name))
    if path == ADDRESS_PATH:
        return _has_visible_text(_text(doc.get("address_name")))
    return True


def _has_visible_text(text: str | None) -> bool:
    # Whitespace, formatting and isolated combining marks do not form a displayable name.
    return bool(text and any(unicodedata.category(ch)[0] in "LNPS" and ch not in "\u115f\u1160\u2800\u3164\uffa0" for ch in text))


def _place_name(value: object) -> str | None:
    text = _text(value)
    return text[:PLACE_NAME_MAX] if text else None


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", _CONTROL.sub(" ", value)).strip()
    return text or None


def _point(doc: dict) -> LatLng | None:
    try:
        return valid_point(float(doc["y"]), float(doc["x"]))  # y=위도, x=경도
    except (KeyError, TypeError, ValueError):
        return None


def _place_url(value: object) -> str | None:
    text = _text(value)
    if not text:
        return None
    parts = urllib.parse.urlsplit(text)
    return text if parts.scheme in ("http", "https") and parts.hostname and parts.hostname.endswith("kakao.com") and "@" not in parts.netloc else None


class MapService:
    def __init__(self, client: KakaoLocalClient | None, *, unavailable_code: str = "MAP_DISABLED"):
        self._client = client
        self._unavailable = unavailable_code

    @classmethod
    def from_settings(cls, settings, *, transport: Transport = urllib_transport, db=None) -> "MapService":
        """설정만 읽는다(외부 호출 없음). 꺼져 있거나 키가 없으면 모든 조회가 MapError로 끝나고 다른 기능은 그대로 동작한다."""
        if not settings.kakao_local_enabled:
            return cls(None, unavailable_code="MAP_DISABLED")
        # 운영 환경에서 카카오 REST 활성화는 별도 검증·승인 후 결정한다.
        if settings.app_env == "production":
            return cls(None, unavailable_code="MAP_BLOCKED")
        if settings.kakao_rest_api_key is None:
            return cls(None, unavailable_code="MAP_NOT_CONFIGURED")
        try:
            client = KakaoLocalClient(
                settings.kakao_rest_api_key, transport=transport, timeout_s=settings.kakao_timeout_s,
                cache=TtlCache(settings.kakao_cache_ttl_s, settings.kakao_cache_max_entries),
                daily_limit=_limiter(settings, db),
            )
        except MapError as exc:
            return cls(None, unavailable_code=exc.code)
        return cls(client)

    @property
    def available(self) -> bool:
        return self._client is not None

    def _require(self) -> KakaoLocalClient:
        if self._client is None:
            raise MapError(self._unavailable)
        return self._client

    def geocode(self, query: object) -> GeocodeResult | None:
        """주소(지번·도로명) → 좌표. 부산 주소가 아니거나 찾지 못하면 None. 입력 오류는 InvalidMapInput."""
        text = clean_query(query)
        client = self._require()
        body = client.get(ADDRESS_PATH, {"query": text, "page": 1, "size": 10})
        found: list[tuple[dict, LatLng]] = []
        for doc in body["documents"]:
            if not isinstance(doc, dict):
                raise MapError("MAP_BAD_RESPONSE")
            region = next((d for d in (doc.get("road_address"), doc.get("address")) if isinstance(d, dict)), {})
            point = _point(doc)
            if point is not None and _text(region.get("region_1depth_name")) in ("부산", "부산광역시"):
                found.append((doc, point))
        if not found:
            return None
        doc, point = found[0]
        address = doc.get("address") if isinstance(doc.get("address"), dict) else {}
        region = next((d for d in (doc.get("road_address"), address) if isinstance(d, dict)), {})
        district = _text(region.get("region_2depth_name"))
        b_code = _text(address.get("b_code"))
        return GeocodeResult(
            label=_text(doc.get("address_name")) or "", center=point,
            district=district if district in DISTRICTS else None,
            legal_dong_code=b_code if b_code and re.fullmatch(r"\d{10}", b_code) else None,
            candidate_count=len(found),
        )

    def nearby(self, category_code: str, center: LatLng, radius_m: int, *, max_results: int = 45) -> NearbyResult:
        """중심에서 반경 안의 카테고리 장소(직선거리순). max_results(1~675)까지만 가져온다."""
        if category_code not in CATEGORY_CODES:
            raise InvalidMapInput("category")
        center, radius_m, max_results = self._valid_search(center, radius_m, max_results)

        def accept(doc: dict) -> str:
            return "ok" if _text(doc.get("category_group_code")) in (None, category_code) else "other_category"

        places, quality, total = self._search(CATEGORY_PATH, {"category_group_code": category_code}, center, radius_m, max_results, accept)
        # 독립 검증 M1: 고유 ID·쪽 간 메타·노출 한도·형식까지 맞아야 '전체'로 본다(중복 2건을 고유 1건으로 받고 완전하다고 하던 결함).
        complete = (quality["reached_end"] and not quality["meta_changed"] and not quality["pageable_short"]
                    and quality["duplicates"] == 0 and quality["skipped_invalid"] == 0 and quality["other_category"] == 0
                    and total is not None and quality["received"] == total and not quality["limited"])
        notes = ["거리는 직선거리이며 실제 이동 거리와 다를 수 있어요.", "카카오 검색 결과 기준이며 실제 전체 시설 수와 다를 수 있어요."]
        if not complete:
            notes.append("검색 결과가 많거나 일부가 확인되지 않아 전체 목록이 아닐 수 있어요.")
        return NearbyResult(center, radius_m, places, total, complete, quality, category_code=category_code, notes=notes)

    def nearby_keyword(self, facility: str, center: LatLng, radius_m: int, *, max_results: int = 45) -> NearbyResult:
        """카테고리 코드가 없는 선호 시설(공원·도서관·체육시설)의 키워드 검색. 결과는 항상 불완전(complete=False)으로 표시한다."""
        spec = FACILITY_KEYWORDS.get(facility)
        if spec is None:
            raise InvalidMapInput("facility")
        center, radius_m, max_results = self._valid_search(center, radius_m, max_results)

        def accept(doc: dict) -> str:
            segments = [part.strip() for part in (_text(doc.get("category_name")) or "").split(">")]
            return "ok" if any(token in segment for segment in segments for token in spec.tokens) else "other_category"

        places, quality, total = self._search(KEYWORD_PATH, {"query": spec.query}, center, radius_m, max_results, accept)
        notes = ["거리는 직선거리이며 실제 이동 거리와 다를 수 있어요.",
                 "키워드 검색 결과라 이름에 검색어가 없는 시설은 빠질 수 있어요. 실제 전체 시설 수가 아니에요."]
        return NearbyResult(center, radius_m, places, total, False, quality, keyword=spec.query,
                            count_basis="kakao_keyword_results", notes=notes)

    @staticmethod
    def _valid_search(center: object, radius_m: object, max_results: object) -> tuple[LatLng, int, int]:
        if not isinstance(center, LatLng):
            raise InvalidMapInput("point")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= CATEGORY_PAGE_SIZE * CATEGORY_MAX_PAGES:
            raise InvalidMapInput("max_results")
        return valid_point(center.lat, center.lng), valid_radius(radius_m), max_results

    def _search(self, path: str, base: dict, center: LatLng, radius_m: int, max_results: int, accept) -> tuple[list[Place], dict, int | None]:
        """쪽을 넘기며 받는다. 고유 장소 ID로 모으고 영향(중복·형식 불량·분류 불일치·반경 밖·결과 제한·메타 변화)을 따로 센다."""
        client = self._require()
        places: dict[str, Place] = {}
        quality = {"pages": 0, "received": 0, "unique": 0, "duplicates": 0, "skipped_invalid": 0, "other_category": 0,
                   "outside_radius": 0, "reached_end": False, "limited": False, "meta_changed": False, "pageable_short": False}
        first_meta: tuple[int, int] | None = None
        seen: set[str] = set()
        for page in range(1, math.ceil(max_results / CATEGORY_PAGE_SIZE) + 1):
            body = client.get(path, base | {"x": f"{center.lng:.7f}", "y": f"{center.lat:.7f}", "radius": radius_m,
                                            "page": page, "size": CATEGORY_PAGE_SIZE, "sort": "distance"})
            meta = body["meta"]
            pair = (meta["total_count"], meta["pageable_count"])
            first_meta = first_meta or pair
            quality["meta_changed"] |= pair != first_meta  # 쪽을 넘기는 동안 전체 건수가 바뀌면 행이 밀렸을 수 있다.
            quality["pageable_short"] |= meta["pageable_count"] < meta["total_count"]  # 카카오 노출 한도로 일부만 받을 수 있음
            quality["pages"] += 1
            quality["received"] += len(body["documents"])
            for doc in body["documents"]:
                place_id = _text(doc.get("id"))
                if place_id and place_id in seen:
                    quality["duplicates"] += 1
                    continue
                if place_id:
                    seen.add(place_id)
                verdict = accept(doc)
                if verdict != "ok":
                    quality[verdict] += 1
                    continue
                place = self._place(doc, center)
                if place is None:
                    quality["skipped_invalid"] += 1
                elif straight_distance_m(center, place.center) > radius_m:
                    # 반경 판정은 반올림 전 실제 거리로 한다(4차 독립 검증: 100.25m가 100m 반경에 들어가던 결함). 표시용만 반올림.
                    quality["outside_radius"] += 1  # 카카오 반경 계산과의 미세한 차이 포함. 목록에서만 뺀다.
                else:
                    places[place.id] = place
            if meta["is_end"] is True:
                quality["reached_end"] = True
                break
        ordered = sorted(places.values(), key=lambda p: (p.distance_m, p.id))
        quality["unique"] = len(seen)
        quality["limited"] = not quality["reached_end"] or len(ordered) > max_results
        return ordered[:max_results], quality, first_meta[0] if first_meta else None

    @staticmethod
    def _place(doc: dict, center: LatLng) -> Place | None:
        place_id, name, point = _text(doc.get("id")), _place_name(doc.get("place_name")), _point(doc)
        if not place_id or not _PLACE_ID.fullmatch(place_id) or not name or point is None:
            return None  # 식별·위치를 확인할 수 없는 항목은 표시하지 않는다.
        distance = straight_distance_m(center, point)
        return Place(
            id=place_id, name=name, category_code=_text(doc.get("category_group_code")) or "",
            category_name=_text(doc.get("category_name")), address=_text(doc.get("address_name")),
            road_address=_text(doc.get("road_address_name")), phone=_text(doc.get("phone")),
            center=point, distance_m=int(round(distance)), place_url=_place_url(doc.get("place_url")),
        )
