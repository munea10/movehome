// API 계약 타입(docs/API_CONTRACT.md 제안 초안 기준, 팀 합의 전). 단위: 금액=만원, 거리=m, 날짜=ISO 8601.

export type Source = {
  title: string
  provider: string
  /** 원문 링크. 실제 근거 기반 답변에는 유효한 링크가 최소 하나 있어야 한다(FR-004). */
  url: string | null
  /** 알 수 없으면 null. 임의로 만들지 않는다. */
  baseDate: string | null
}

/** 개발용 Mock 응답에만 붙는 표시. 실제 백엔드는 생략하거나 false. */
export type MockMeta = { isMock?: boolean }

/** 정해진 구·군/가구/연령/시설 코드값은 미확정이라 우선 문자열로 둔다. */
export type Code = string

export type LatLng = { lat: number; lng: number }

// ── 생활 조건 / 동네 추천 (FR-006~008) ─────────────────────────
export type LivingConditions = {
  workLocation: string
  householdType: Code
  housingType: Code
  /** 만원. 제한 없음은 null */
  budget: { depositMax: number | null; monthlyRentMax: number | null }
  facilities: Code[]
  ageGroup?: Code
  district?: Code
}

/** GET /api/session/conditions. 서버 세션이 없으면 conditions: null(계약 초안, 미합의) */
export type SessionConditionsResponse = MockMeta & { conditions: LivingConditions | null }

export type Neighborhood = {
  id: string
  rank: number
  name: string
  district: string
  center: LatLng
  /** 추천 이유 1문장 이상 */
  reason: string
  /** 자료 없으면 null. 표본 수·기간·전세 값은 실제 백엔드가 줄 때만 있다(계약 초안에 추가 제안). */
  rent: {
    avgMonthly: number | null
    avgDeposit: number | null
    housingType?: Code
    samples?: number
    monthlySamples?: number
    jeonseAvgDeposit?: number | null
    jeonseSamples?: number
    period?: string | null
  } | null
  /** 가까운 도시철도역. center는 지도 표시용(계약 초안에 추가 제안), 위치를 모르면 null 또는 생략 */
  station: { name: string; line: string; distanceM: number; center?: LatLng | null } | null
  /** 시설 코드별 검색 결과 수(실제 전체 시설 수 아님). 자료 없으면 null */
  facilityCounts: Record<Code, number> | null
  /** 코드별로 검색 상한에 걸려 'n곳 이상'인지(실제 백엔드만) */
  facilityCountsAtLeast?: Record<Code, boolean> | null
  /** 임시 점수(0~1)와 구성요소. 실제 백엔드만 준다. */
  score?: { total: number; components: Record<string, number> }
  /** 지도에 표시할 인근 선호 시설 위치(FR-008, 계약 초안에 추가 제안). 자료 없으면 null 또는 생략 */
  facilities?: NearbyFacility[] | null
  sources: Source[]
}

export type NearbyFacility = {
  /** 선호 시설 코드(생활 조건의 facilities와 같은 코드) */
  code: Code
  name: string
  distanceM: number | null
  /** 위치를 모르면 null. 이때 지도에는 표시하지 않고 목록에만 보여 준다. */
  center: LatLng | null
}

/** 추천 근거 확보 상태. complete가 false면 일부 자료가 없어 정상적인 전체 추천이 아니다(실제 백엔드만). */
export type RecommendCoverage = { complete?: boolean; missing: string[]; notes: string[] }

export type RecommendResponse = MockMeta & { neighborhoods: Neighborhood[]; coverage?: RecommendCoverage }

// ── 동네 비교 (FR-009, 계약 초안 미합의) ──────────────────────────
/** 비교 요청. 동네 ID 2~3개만 보낸다(조건·개인정보 없음). */
export type CompareRequest = { ids: string[] }

/** 비교표에 필요한 값만 담는다. 값을 모르면 null(화면에는 '자료 없음'). */
export type NeighborhoodCompareItem = Pick<Neighborhood, 'id' | 'name' | 'district' | 'rent' | 'station' | 'facilityCounts' | 'sources'>

export type CompareResponse = MockMeta & { neighborhoods: (NeighborhoodCompareItem & Pick<Neighborhood, 'facilityCountsAtLeast'>)[]; coverage?: RecommendCoverage }

// ── 학교 정보 (FR-015·016, 계약 초안 미합의) ───────────────────────
export type SchoolLevel = 'elementary' | 'middle' | 'high'

/** 검색 반경(m). 기본 2km, 결과가 없을 때 사용자 확인 후 5km. */
export type SchoolRadius = 2000 | 5000

export type SchoolSearchRequest = { query: string; radiusM: SchoolRadius }

export type SchoolItem = {
  id: string
  name: string
  level: SchoolLevel
  address: string
  /** 공립·사립·국립 등. 모르면 null */
  establishmentType: string | null
  /** 남녀공학·남학교·여학교 등. 모르면 null */
  coeducation: string | null
  /** 홈페이지. 없으면 null */
  website: string | null
  /** 검색 위치로부터의 거리(m). 모르면 null */
  distanceM: number | null
  /** 위치를 모르면 null. 이때 지도에는 표시하지 않고 목록에만 보여 준다. */
  center: LatLng | null
}

export type SchoolSearchResponse = MockMeta & {
  /** 입력한 동네·주소를 위치로 찾았는지. false면 schools는 비어 있다(UC-005 E1). */
  locationFound: boolean
  /** 찾은 위치. center를 모르면 null */
  location: { label: string; center: LatLng | null } | null
  radiusM: SchoolRadius
  schools: SchoolItem[]
  sources: Source[]
  /** 부산 초·중·고 중 위치를 확인하지 못해 결과에 나올 수 없는 학교 수(실제 백엔드만) */
  coverage?: { schoolsTotal: number; unlocatedSchools: number; addressMissing: number }
}

// ── 혜택 (FR-010, 011) ────────────────────────────────────────
export type BenefitItem = {
  id: string
  title: string
  agency: string
  /** 부산시 / 구·군 구분(계약 초안에 추가 제안) */
  level: 'city' | 'district'
  target: string
  summary: string
  applyMethod: string
  url: string | null
  baseDate: string | null
}

export type BenefitListResponse = MockMeta & {
  items: BenefitItem[]
  /** 선택 구·군 혜택이 없어 부산 전체 혜택으로 대체했는지 */
  isCityWideFallback: boolean
}

export type BenefitDetail = BenefitItem & {
  content: string
  contact: string | null
  /** "최종 자격은 소관 기관에서 확인" 안내 문구 */
  notice: string
  /** 신청 기간(계약 초안에 추가 제안). 상시·미확인이면 null 또는 생략 */
  applyPeriod?: string | null
}

export type BenefitDetailResponse = MockMeta & BenefitDetail

// ── 데이터 출처 (FR-017) ──────────────────────────────────────
export type DataSource = {
  id: string
  /** 데이터명 */
  name: string
  /** 제공 기관(출처) */
  agency: string
  /** 이용 조건·이용허락범위. 확인되지 않은 조건을 만들지 않는다. */
  usageTerms: string
  /** 수집·갱신 주기(계약 초안에 추가 제안). 미정이면 null */
  updateCycle: string | null
  /** 서비스에 반영한 정보 기준일(ISO). 아직 수집 전이면 null */
  baseDate: string | null
  /** 원문(제공처) 링크. Mock에서만 null 허용 */
  url: string | null
}

export type DataSourceListResponse = MockMeta & { items: DataSource[] }

// ── 상담 / 이미지 (FR-001~005, 012~014). 화면은 이후 단계에서 구현 ──
export type Intent = 'settlement' | 'neighborhood' | 'benefit' | 'school' | 'other'

export type ChatRequest = { query: string }

type GroundedAnswer = { noEvidence: false; answer: string; sources: Source[] }
type NoEvidence = { noEvidence: true; answer: null; sources: [] }

type School = {
  name: string
  address: string
  establishmentType: string | null
  coeducation: string | null
  website: string | null
  center: LatLng | null
}

type ChatIntentResult =
  | { intent: 'settlement' | 'other'; result: null }
  | { intent: 'neighborhood'; result: Omit<RecommendResponse, keyof MockMeta> }
  | { intent: 'benefit'; result: Omit<BenefitListResponse, keyof MockMeta> }
  | { intent: 'school'; result: { schools: School[] } }

export type ChatResponse = MockMeta & { messageId: string } & (
  | (GroundedAnswer & ChatIntentResult)
  | (NoEvidence & { intent: Intent; result: null })
)

export type NoticeSummary = {
  title: string
  summary: string
  /** 안내문에 기한이 없으면 null */
  deadline: string | null
  items: string[]
}

export type WasteGuide = {
  itemName: string
  district: Code
  method: string
  /** 배출 요일. 확인하지 못했으면 빈 배열 */
  days: string[]
  /** 배출 시간. 확인하지 못했으면 null */
  time: string | null
}

export type ImageChatResponse = MockMeta & {
  messageId: string
  /** 개인정보 마스킹이 적용됐는지(AI-REQ-03) */
  masked: boolean
} & (
  | (NoEvidence & { imageType: 'notice' | 'waste' | 'unknown'; notice: null; waste?: null })
  | (GroundedAnswer & (
      | { imageType: 'notice'; notice: NoticeSummary; waste?: null }
      | { imageType: 'waste'; notice: null; waste: WasteGuide; needsDistrict?: false }
      /** 구·군 정보 없이 요청해 배출 정보를 조회하지 못한 경우(UC-004 E3). 화면에서 구·군을 고르게 한다. */
      | { imageType: 'waste'; notice: null; waste: null; needsDistrict: true }
      | { imageType: 'unknown'; notice: null; waste?: null }
    ))
)

// ── 답변 피드백 (FR-019, 계약 초안 미합의) ─────────────────────────
/** 답변 ID와 도움 여부만 보낸다. 질문 원문·이미지·생활 조건·사용자 식별 정보는 보내지 않는다. */
export type FeedbackRequest = { messageId: string; helpful: boolean }

export type FeedbackResponse = MockMeta & { saved: boolean }

// ── 관리자 데이터 갱신 (FR-018, 계약 초안 미합의) ─────────────────────
/** 갱신 대상 데이터 종류. 코드값은 미확정(DATA-01~07 대응 제안). */
export type AdminDatasetId = 'benefits' | 'rent' | 'stations' | 'waste' | 'schools' | 'documents'

export type AdminLoginRequest = { username: string; password: string }

/** 인증 결과. 세션(쿠키)은 서버가 관리하고 프론트는 비밀번호·토큰을 저장하지 않는다. */
export type AdminLoginResponse = MockMeta & { authenticated: true }

export type AdminJobStatus = 'queued' | 'running' | 'succeeded' | 'failed'

export type AdminJob = MockMeta & {
  jobId: string
  dataset: AdminDatasetId
  status: AdminJobStatus
  /** 처리 건수. 성공 전이면 null */
  processedCount: number | null
  /** 완료(성공·실패) 시각(ISO 8601). 진행 중이면 null */
  finishedAt: string | null
  /** 성공한 뒤 서비스에 반영된 정보 기준일(ISO). 모르면 null */
  baseDate: string | null
  /** 실패 사유 코드(대문자·숫자·밑줄). 서버 오류 원문은 화면에 표시하지 않는다. */
  failureCode: string | null
  /** 실패했을 때 기존 데이터를 그대로 유지했는지(UC-008 E1). 실패가 아니면 null */
  keptExistingData: boolean | null
}
