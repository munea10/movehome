import { useQuery } from '@tanstack/react-query'
import { checkSession, expireSession, scheduleSessionCheck } from '@/lib/session'
import { apiGet, apiPost, type RequestOptions } from './client'
import { ApiError, fallbackMessage } from './errors'
import { isMockEnabledFor } from './mock-config'
import type { BenefitDetailResponse, BenefitListResponse, Code } from './types'

export type BenefitQuery = { district?: Code; ageGroup?: Code; householdType?: Code }

/** 상세 조회 캐시 키 접두어. 개인 조건은 키에 넣지 않는다(혜택 ID만 사용). */
export const BENEFIT_DETAIL_KEY = 'benefit-detail'

// ── 응답 검증(FR-010·011). 자격 판단·필터링은 백엔드 책임이며 여기서는 형식만 확인한다. ──
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
const isNullableText = (value: unknown) => value === null || isText(value)

/** 경로에 안전하게 쓸 수 있는 혜택 ID인지 확인한다. 잘못된 ID는 요청 없이 '찾을 수 없음'으로 처리한다. */
export const isValidBenefitId = (id: unknown): id is string => typeof id === 'string' && /^[A-Za-z0-9_-]{1,100}$/.test(id)

/** 사용자 정보(계정)가 없는 절대 http(s) 주소만 통과시킨다. 아니면 null. */
export function safeHttpUrl(value: unknown): string | null {
  if (typeof value !== 'string' || /\s|\\/.test(value) ||
    [...value].some((character) => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127) ||
    !/^https?:\/\/[^/]/i.test(value) || !URL.canParse(value)) return null
  const url = new URL(value)
  return url.username || url.password || !url.hostname ? null : url.href
}

function isBaseDate(value: unknown) {
  if (value === null) return true
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}(?:$|T)/.test(value) || !Number.isFinite(Date.parse(value))) return false
  const day = value.slice(0, 10)
  return new Date(day).toISOString().slice(0, 10) === day
}

/** 실제 응답은 유효한 원문 링크가 필수이고, Mock은 링크 없음(연동 예정)을 허용한다. */
function isBenefitItem(value: unknown, allowMissingLink: boolean): value is Record<string, unknown> {
  if (!isRecord(value)) return false
  const { id, title, agency, level, target, summary, applyMethod, url, baseDate } = value
  return isValidBenefitId(id) && [title, agency, target, summary, applyMethod].every(isText) &&
    (level === 'city' || level === 'district') && isBaseDate(baseDate) &&
    (url === null ? allowMissingLink : safeHttpUrl(url) !== null)
}

/** Mock 모드에서는 isMock: true만, 실제 모드에서는 Mock 표시가 없는 응답만 받는다. */
const isExpectedMode = (body: Record<string, unknown>, mock: boolean) =>
  mock ? body.isMock === true : body.isMock === undefined || body.isMock === false

function isValidList(body: unknown): boolean {
  const mock = isMockEnabledFor('benefits')
  if (!isRecord(body) || !isExpectedMode(body, mock) || typeof body.isCityWideFallback !== 'boolean' ||
    !Array.isArray(body.items)) return false
  const ids = new Set<unknown>()
  return body.items.every((item) => {
    if (!isBenefitItem(item, mock) || ids.has(item.id) || (body.isCityWideFallback && item.level !== 'city')) return false
    ids.add(item.id)
    return true
  })
}

function isValidDetail(body: unknown, id: string): boolean {
  const mock = isMockEnabledFor('benefits')
  return isRecord(body) && isExpectedMode(body, mock) && isBenefitItem(body, mock) && body.id === id &&
    isText(body.content) && isNullableText(body.contact) && isText(body.notice) &&
    (body.applyPeriod === undefined || isNullableText(body.applyPeriod))
}

/** 조건은 URL이 아니라 JSON 본문으로 보낸다. */
export const getBenefits = ({ district, ageGroup, householdType }: BenefitQuery, opts?: RequestOptions) =>
  apiPost<BenefitListResponse>('/api/benefits', { district, ageGroup, householdType }, { ...opts, validate: isValidList })

export const getBenefitDetail = (id: string, opts?: RequestOptions) =>
  apiGet<BenefitDetailResponse>(`/api/benefits/${encodeURIComponent(id)}`, {
    ...opts,
    validate: (body) => isValidDetail(body, id),
  })

/** 혜택 ID만 키로 쓰는 상세 조회. 유효하지 않은 ID는 요청하지 않는다. */
export function safeBenefitError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const status = error instanceof ApiError ? error.status : 0
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE']
  const retryable = error instanceof ApiError && error.retryable && status !== 404 && !blocked.includes(code)
  return new ApiError(status, code, fallbackMessage(code), retryable)
}

export function useBenefitDetail(id: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: [BENEFIT_DETAIL_KEY, id],
    queryFn: async ({ signal }) => {
      if (!isValidBenefitId(id) || checkSession()) throw safeBenefitError(undefined)
      scheduleSessionCheck()
      try {
        const detail = await getBenefitDetail(id, { signal })
        if (checkSession()) throw safeBenefitError(undefined)
        return detail
      } catch (error) {
        const failure = safeBenefitError(error)
        if (!signal.aborted && failure.code === 'SESSION_EXPIRED') expireSession('session-expired')
        throw failure
      }
    },
    enabled: enabled && isValidBenefitId(id),
  })
}
