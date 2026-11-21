import { apiPost, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { safeHttpUrl } from './benefits'
import { isMockEnabledFor } from './mock-config'
import type { LivingConditions, RecommendResponse } from './types'

// ── 응답 검증(FR-007·008). 추천 점수 계산은 백엔드 책임이며 여기서는 형식만 확인한다. ──
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
const isNum = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const isNullableNum = (value: unknown) => value === null || isNum(value)

const isLatLng = (value: unknown) =>
  isRecord(value) && isNum(value.lat) && isNum(value.lng) && Math.abs(value.lat) <= 90 && Math.abs(value.lng) <= 180
/** 위치를 모르면 null 또는 생략을 허용한다. */
const isOptionalLatLng = (value: unknown) => value === undefined || value === null || isLatLng(value)

function isSource(value: unknown, allowMissingLink: boolean): boolean {
  if (!isRecord(value)) return false
  const { title, provider, url, baseDate } = value
  return isText(title) && isText(provider) && (baseDate === null || typeof baseDate === 'string') &&
    (url === null ? allowMissingLink : safeHttpUrl(url) !== null)
}

function isFacility(value: unknown): boolean {
  return isRecord(value) && isText(value.code) && isText(value.name) && isNullableNum(value.distanceM) && value.center !== undefined && isOptionalLatLng(value.center)
}

function isNeighborhood(value: unknown, mock: boolean): boolean {
  if (!isRecord(value)) return false
  const { id, rank, name, district, center, reason, rent, station, facilityCounts, facilities, sources } = value
  return isText(id) && /^[A-Za-z0-9_-]{1,100}$/.test(id) && [name, district, reason].every(isText) &&
    Number.isInteger(rank) && (rank as number) >= 1 && isLatLng(center) &&
    (rent === null || (isRecord(rent) && isNullableNum(rent.avgMonthly) && isNullableNum(rent.avgDeposit))) &&
    (station === null || (isRecord(station) && isText(station.name) && isText(station.line) && isNum(station.distanceM) && isOptionalLatLng(station.center))) &&
    (facilityCounts === null || (isRecord(facilityCounts) && Object.values(facilityCounts).every(isNum))) &&
    (facilities === undefined || facilities === null || (Array.isArray(facilities) && facilities.every(isFacility))) &&
    Array.isArray(sources) && sources.every((source) => isSource(source, mock)) && (mock || sources.length > 0)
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
