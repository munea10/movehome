// API 응답 타입. FastAPI(Pydantic) 모델과 1:1로 맞춘다. 단위: 금액=만원, 거리=m, 날짜=ISO 8601.

export type Source = {
  title: string
  provider: string
  url: string | null
  baseDate: string | null
}

export type DistrictLevel = 'city' | 'district'

export type NeighborhoodPreview = {
  id: string
  rank: number
  name: string
  district: string
  reason: string
  /** null = 자료 없음 */
  avgMonthlyRent: number | null
  avgDeposit: number | null
  nearestStation: { name: string; line: string; distanceM: number } | null
  facilityCount: number | null
  /** 지도 미리보기에서 마커 위치(0~100%). 실제 연동 시 lat/lng로 대체 */
  mapPosition: { x: number; y: number }
}

export type BenefitPreview = {
  id: string
  title: string
  agency: string
  level: DistrictLevel
  target: string
  summary: string
  applyMethod: string
}

export type HomePreviewResponse = {
  /** 개발용 Mock 응답 여부. 실제 백엔드는 false를 반환한다. */
  isMock: boolean
  conditionLabel: string[]
  neighborhoods: NeighborhoodPreview[]
  benefits: BenefitPreview[]
  sources: Source[]
}
