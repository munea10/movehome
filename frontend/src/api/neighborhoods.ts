import { apiPost, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'
import { isLatLng, isNullableNum, isNum, isOptionalLatLng, isRecord, isSource, isText } from './validators'
import type { CompareResponse, LivingConditions, RecommendResponse } from './types'

// ── 응답 검증(FR-007·008). 추천 점수 계산은 백엔드 책임이며 여기서는 형식만 확인한다. ──
function isFacility(value: unknown): boolean {
  return isRecord(value) && isText(value.code) && isText(value.name) && isNullableNum(value.distanceM) && value.center !== undefined && isOptionalLatLng(value.center)
}

/** 추천·비교 응답이 함께 쓰는 값(주거비·역·시설 수·출처) 검증. */
function hasComparableFields(value: Record<string, unknown>, mock: boolean): boolean {
  const { rent, station, facilityCounts, sources } = value
  return (rent === null || (isRecord(rent) && isNullableNum(rent.avgMonthly) && isNullableNum(rent.avgDeposit))) &&
    (station === null || (isRecord(station) && isText(station.name) && isText(station.line) && isNum(station.distanceM) && isOptionalLatLng(station.center))) &&
    (facilityCounts === null || (isRecord(facilityCounts) && Object.values(facilityCounts).every(isNum))) &&
    Array.isArray(sources) && sources.every((source) => isSource(source, mock)) && (mock || sources.length > 0)
}

const isNeighborhoodId = (id: unknown): id is string => isText(id) && /^[A-Za-z0-9_-]{1,100}$/.test(id)

function isNeighborhood(value: unknown, mock: boolean): boolean {
  if (!isRecord(value)) return false
  const { id, rank, name, district, center, reason, facilities } = value
  return isNeighborhoodId(id) && [name, district, reason].every(isText) &&
    Number.isInteger(rank) && (rank as number) >= 1 && isLatLng(center) &&
    (facilities === undefined || facilities === null || (Array.isArray(facilities) && facilities.every(isFacility))) &&
    hasComparableFields(value, mock)
}

/** 상위 3곳 이하, 순위·ID 중복 없음. Mock 모드는 isMock: true만, 실제 모드는 Mock 표시가 없는 응답만 받는다. */
function isValidRecommendation(body: unknown): boolean {
  const mock = isMockEnabledFor('neighborhoods')
  if (!isRecord(body) || !(mock ? body.isMock === true : body.isMock === undefined || body.isMock === false)) return false
  const list = body.neighborhoods
  if (!Array.isArray(list) || list.length > 3 || !list.every((item) => isNeighborhood(item, mock))) return false
  const items = list as { id: string; rank: number }[]
  return new Set(items.map((n) => n.id)).size === items.length && new Set(items.map((n) => n.rank)).size === items.length
}

// 추천 점수 계산은 백엔드 책임이다. 조건은 URL이 아니라 POST 본문으로 보낸다.
export const recommendNeighborhoods = (conditions: LivingConditions, opts?: RequestOptions) =>
  apiPost<RecommendResponse>('/api/neighborhoods/recommend', conditions, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.text,
    validate: isValidRecommendation,
  })

// ── 동네 비교(FR-009). 평균 실거래가·거리·시설 수 계산은 백엔드 책임이며 여기서는 형식과 요청한 동네와의 일치만 확인한다. ──
export const isValidCompareIds = (ids: readonly string[]) =>
  ids.length >= 2 && ids.length <= 3 && new Set(ids).size === ids.length && ids.every(isNeighborhoodId)

/** 요청한 동네와 같은 동네만, 중복 없이 받는다. 다른 동네가 섞인 응답은 비교하지 않는다. */
function isValidCompare(body: unknown, ids: readonly string[]): boolean {
  const mock = isMockEnabledFor('neighborhoods')
  if (!isRecord(body) || !(mock ? body.isMock === true : body.isMock === undefined || body.isMock === false)) return false
  const list = body.neighborhoods
  if (!Array.isArray(list) || list.length !== ids.length) return false
  const got = list.map((item) => (isRecord(item) ? item.id : undefined))
  return ids.every((id) => got.includes(id)) &&
    list.every((item) => isRecord(item) && [item.name, item.district].every(isText) && hasComparableFields(item, mock))
}

/** 동네 ID만 POST 본문으로 보낸다. 생활 조건·개인정보는 보내지 않는다. */
export const compareNeighborhoods = (ids: readonly string[], opts?: RequestOptions) =>
  apiPost<CompareResponse>('/api/neighborhoods/compare', { ids }, {
    ...opts,
    validate: (body) => isValidCompare(body, ids),
  })
