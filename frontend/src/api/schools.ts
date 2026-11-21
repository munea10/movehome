import { apiPost, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { safeHttpUrl } from './benefits'
import { ApiError, fallbackMessage } from './errors'
import { isMockEnabledFor } from './mock-config'
import { isNum, isOptionalLatLng, isRecord, isSource, isText } from './validators'
import type { SchoolRadius, SchoolSearchResponse } from './types'

/** 주소·동네 입력 한도. 서버로 보내기 전에 화면에서도 같은 기준으로 확인한다. */
export const SCHOOL_QUERY_MAX = 100
export const SCHOOL_RADIUS_M = { default: 2000, expanded: 5000 } as const satisfies Record<string, SchoolRadius>

const LEVELS = ['elementary', 'middle', 'high']
const isNullableText = (value: unknown) => value === null || isText(value)

// ── 응답 검증(FR-015·016). 주소 좌표 변환·반경 검색·거리 계산은 백엔드 책임이며 여기서는 형식만 확인한다. ──
function isSchool(value: unknown, radiusM: number): boolean {
  if (!isRecord(value)) return false
  const { id, name, level, address, establishmentType, coeducation, website, distanceM, center } = value
  return isText(id) && /^[A-Za-z0-9_-]{1,100}$/.test(id) && isText(name) && isText(address) &&
    LEVELS.includes(level as string) && isNullableText(establishmentType) && isNullableText(coeducation) &&
    (website === null || safeHttpUrl(website) !== null) &&
    // 요청한 반경 밖의 학교가 섞인 응답은 받지 않는다.
    (distanceM === null || (isNum(distanceM) && distanceM >= 0 && distanceM <= radiusM)) &&
    center !== undefined && isOptionalLatLng(center)
}

/** Mock 모드에서는 isMock: true만, 실제 모드에서는 Mock 표시가 없는 응답만 받는다. 요청한 반경과 같은 반경의 응답만 받는다. */
function isValidSearch(body: unknown, radiusM: SchoolRadius): boolean {
  const mock = isMockEnabledFor('schools')
  if (!isRecord(body) || !(mock ? body.isMock === true : body.isMock === undefined || body.isMock === false)) return false
  const { locationFound, location, schools, sources } = body
  if (typeof locationFound !== 'boolean' || body.radiusM !== radiusM || !Array.isArray(schools) || !Array.isArray(sources)) return false
  if (!locationFound) return location === null && schools.length === 0
  if (!isRecord(location) || !isText(location.label) || location.center === undefined || !isOptionalLatLng(location.center)) return false
  if (!schools.every((school) => isSchool(school, radiusM))) return false
  const ids = (schools as { id: string }[]).map((school) => school.id)
  return new Set(ids).size === ids.length && sources.every((source) => isSource(source, mock)) && (mock || sources.length > 0)
}

/** 주소는 개인정보일 수 있어 URL이 아니라 POST 본문으로만 보낸다. */
export const searchSchools = (query: string, radiusM: SchoolRadius, opts?: RequestOptions) =>
  apiPost<SchoolSearchResponse>('/api/schools/search', { query, radiusM }, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.default,
    validate: (body) => isValidSearch(body, radiusM),
  })

/** 서버 메시지는 입력한 주소를 되풀이할 수 있어 화면에는 코드별 고정 문구만 보여 준다. */
export function safeSchoolError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const status = error instanceof ApiError ? error.status : 0
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(status, code, fallbackMessage(code), retryable)
}
