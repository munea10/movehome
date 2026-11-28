"""요청·응답 스키마. 생활 조건(FR-006) 서버 검증은 프론트 lib/conditions.ts의 규칙과 같다.

코드값과 금액 범위는 API 계약 미확정 상태의 임시 값이다(docs/API_CONTRACT.md).
"""
import re
import unicodedata
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

HOUSEHOLD_TYPES = ("single", "couple", "with-children", "other")
HOUSING_TYPES = ("monthly", "jeonse")
FACILITIES = ("subway-area", "mart", "convenience-store", "park", "hospital", "library", "gym", "cafe")
AGE_GROUPS = ("under-19", "19-34", "35-49", "50-64", "65-plus")
DISTRICTS = (
    "강서구", "금정구", "기장군", "남구", "동구", "동래구", "부산진구", "북구",
    "사상구", "사하구", "서구", "수영구", "연제구", "영도구", "중구", "해운대구",
)
LIMITS = {"deposit": (0, 50_000), "monthlyRent": (1, 500), "jeonse": (100, 100_000)}
MAX_LOCATION = 30
_LOCATION_CHARS = re.compile(r"^[가-힣A-Za-z0-9\s·\-().]+$")
_HAS_LETTER = re.compile(r"[가-힣A-Za-z]")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class Budget(Strict):
    depositMax: StrictInt | None
    monthlyRentMax: StrictInt | None


class LivingConditions(Strict):
    workLocation: str
    householdType: Literal["single", "couple", "with-children", "other"]
    housingType: Literal["monthly", "jeonse"]
    budget: Budget
    facilities: list[Literal["subway-area", "mart", "convenience-store", "park", "hospital", "library", "gym", "cafe"]] = Field(min_length=1, max_length=len(FACILITIES))
    ageGroup: Literal["under-19", "19-34", "35-49", "50-64", "65-plus"] | None = None
    district: Literal[DISTRICTS] | None = None  # type: ignore[valid-type]

    @field_validator("workLocation")
    @classmethod
    def _location(cls, value: str) -> str:
        text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()
        if not text or len(text) > MAX_LOCATION or not _LOCATION_CHARS.match(text) or not _HAS_LETTER.search(text):
            raise ValueError("invalid location")
        return text

    @field_validator("facilities")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate facility")
        # 저장 순서를 정해 두어 같은 조건이면 같은 값이 되게 한다(프론트와 동일).
        return [code for code in FACILITIES if code in value]

    @model_validator(mode="after")
    def _budget(self) -> "LivingConditions":
        deposit, rent = self.budget.depositMax, self.budget.monthlyRentMax
        if self.housingType == "monthly":
            ok = deposit is not None and rent is not None and _within(deposit, "deposit") and _within(rent, "monthlyRent")
        else:  # 전세: 현 계약 초안에서는 전세금 상한을 depositMax에 담고 monthlyRentMax는 null
            ok = deposit is not None and rent is None and _within(deposit, "jeonse")
        if not ok:
            raise ValueError("invalid budget")
        return self

    def to_session(self) -> dict:
        """세션 저장·응답 형식. 선택하지 않은 연령대·구·군은 필드를 생략한다(계약 초안)."""
        return self.model_dump(exclude_none=False, exclude={"ageGroup", "district"}) | (
            {"ageGroup": self.ageGroup} if self.ageGroup else {}
        ) | ({"district": self.district} if self.district else {})


def _within(value: int, name: str) -> bool:
    low, high = LIMITS[name]
    return low <= value <= high


# 로그에 남겨도 되는 요청 필드 이름(사용자가 만든 키와 구분하는 허용 목록)
SCHEMA_FIELDS = frozenset(LivingConditions.model_fields) | frozenset(Budget.model_fields) | {"query", "history", "answer", "conversationId"}


class SchoolSearchRequest(Strict):
    """학교 조회(FR-015). query는 동네·주소·역·학교 이름(정리·검증은 서비스에서), radiusM은 2000(기본) 또는 5000(사용자 확인 후)."""
    query: str = Field(min_length=1, max_length=200)
    radiusM: Literal[2000, 5000]


class CompareRequest(Strict):
    """동네 비교(FR-009). 추천 결과의 행정동 ID 2~3개만(생활 조건·개인정보 없음)."""
    ids: list[str] = Field(min_length=2, max_length=3)

    @field_validator("ids")
    @classmethod
    def _ids(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value) or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", v) for v in value):
            raise ValueError("invalid ids")
        return value


class BenefitQuery(Strict):
    """혜택 조회 조건(FR-010). 세 값이 모두 필요하다."""
    district: Literal[DISTRICTS]  # type: ignore[valid-type]
    ageGroup: Literal["under-19", "19-34", "35-49", "50-64", "65-plus"]
    householdType: Literal["single", "couple", "with-children", "other"]


class ChatHistoryTurn(Strict):
    query: str = Field(min_length=1, max_length=600)
    answer: str | None = Field(default=None, max_length=4000)


class ChatRequest(Strict):
    """상담 질문(FR-001: 1~500자). history는 최근 대화이며 이번 요청에만 쓰고 저장하지 않는다(FR-005)."""
    query: str
    history: list[ChatHistoryTurn] = Field(default_factory=list, max_length=5)
    # 서버가 준 대화 식별자. 이전 대화(history)는 이 식별자가 지금 세션의 대화와 같을 때만 쓴다.
    conversationId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")

    @field_validator("query")
    @classmethod
    def _query(cls, value: str) -> str:
        if not value.strip() or len(value) > 500:
            raise ValueError("invalid query")
        return value


class ChatResetRequest(Strict):
    """새 대화: 지울 대화 식별자(서버가 준 값). 없으면 지울 것이 없다."""
    conversationId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")


class BenefitItem(BaseModel):
    id: str
    title: str
    agency: str
    level: Literal["city", "district"]
    target: str
    summary: str
    applyMethod: str
    url: str
    baseDate: date | None


class BenefitListResponse(BaseModel):
    items: list[BenefitItem]
    isCityWideFallback: bool


class BenefitDetailResponse(BenefitItem):
    content: str
    contact: str | None
    applyPeriod: str | None
    notice: str


class DataSourceItem(BaseModel):
    id: str
    name: str
    agency: str
    usageTerms: str
    updateCycle: str | None
    baseDate: date | None
    url: str
    # 확장(팀 합의 전): 자료 확보 상태와 마지막 성공 수집일, 최근 시도 실패 여부
    status: str
    statusLabel: str
    lastCollectedAt: date | None
    lastAttemptFailed: bool


class DataSourceListResponse(BaseModel):
    items: list[DataSourceItem]


class ConditionsResponse(BaseModel):
    conditions: dict | None


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable", "not_configured"]
    vectorStore: Literal["ok", "unavailable", "not_configured"]
