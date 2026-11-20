import { apiPost, apiPostForm, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'
import type { ChatRequest, ChatResponse, ImageChatResponse, Source } from './types'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isSource(source: unknown): source is Source {
  if (!isRecord(source)) return false
  const { title, provider, url, baseDate } = source
  return (
    typeof title === 'string' && title.trim().length > 0 &&
    typeof provider === 'string' && provider.trim().length > 0 &&
    (baseDate === null || typeof baseDate === 'string') &&
    (url === null || (typeof url === 'string' && /^https?:\/\//i.test(url) && URL.canParse(url)))
  )
}

function hasValidAnswer(body: Record<string, unknown>, allowMissingSourceLink: boolean): boolean {
  const { noEvidence, answer, sources } = body
  if (!Array.isArray(sources)) return false
  if (noEvidence === true) return answer === null && sources.length === 0
  return noEvidence === false && typeof answer === 'string' && answer.trim().length > 0 &&
    sources.every(isSource) && (allowMissingSourceLink || sources.some((source) => typeof source.url === 'string'))
}

const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const isString = (value: unknown): value is string => typeof value === 'string'
const isNullableString = (value: unknown) => value === null || isString(value)
const isNullableNumber = (value: unknown) => value === null || isNumber(value)

function isCenter(value: unknown): boolean {
  return isRecord(value) && isNumber(value.lat) && isNumber(value.lng)
}

function isNeighborhood(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { id, rank, name, district, center, reason, rent, station, facilityCounts, sources } = value
  return [id, name, district, reason].every(isString) && isNumber(rank) && isCenter(center) &&
    (rent === null || (isRecord(rent) && isNullableNumber(rent.avgMonthly) && isNullableNumber(rent.avgDeposit))) &&
    (station === null || (isRecord(station) && isString(station.name) && isString(station.line) && isNumber(station.distanceM))) &&
    (facilityCounts === null || (isRecord(facilityCounts) && Object.values(facilityCounts).every(isNumber))) &&
    Array.isArray(sources) && sources.every(isSource)
}

function isBenefit(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { id, title, agency, level, target, summary, applyMethod, url, baseDate } = value
  return [id, title, agency, target, summary, applyMethod].every(isString) &&
    (level === 'city' || level === 'district') && isNullableString(url) && isNullableString(baseDate)
}

function isSchool(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { name, address, establishmentType, coeducation, website, center } = value
  return isString(name) && isString(address) && [establishmentType, coeducation, website].every(isNullableString) &&
    (center === null || isCenter(center))
}

function hasValidIntentResult({ intent, noEvidence, result }: Record<string, unknown>): boolean {
  switch (intent) {
    case 'settlement':
    case 'other':
      return result === null
    case 'neighborhood':
      return noEvidence === true ? result === null :
        isRecord(result) && Array.isArray(result.neighborhoods) && result.neighborhoods.every(isNeighborhood)
    case 'benefit':
      return noEvidence === true ? result === null :
        isRecord(result) && typeof result.isCityWideFallback === 'boolean' &&
        Array.isArray(result.items) && result.items.every(isBenefit)
    case 'school':
      return noEvidence === true ? result === null :
        isRecord(result) && Array.isArray(result.schools) && result.schools.every(isSchool)
    default:
      return false
  }
}

function isValidChatResponse(body: unknown): boolean {
  if (!isRecord(body) || !isString(body.messageId) || !body.messageId.trim()) return false
  const mockEnabled = isMockEnabledFor('chat')
  const validMode = mockEnabled ? body.isMock === true : body.isMock === undefined || body.isMock === false
  return validMode && hasValidAnswer(body, mockEnabled) && hasValidIntentResult(body)
}

export const sendChat = (input: ChatRequest, opts?: RequestOptions) =>
  apiPost<ChatResponse>('/api/chat', input, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.text,
    validate: isValidChatResponse,
  })

/** image와 선택 필드 query, district를 담은 FormData를 전송한다. */
export const sendImageChat = (form: FormData, opts?: RequestOptions) =>
  apiPostForm<ImageChatResponse>('/api/chat/image', form, {
    ...opts,
    validate: (body) => isRecord(body) && hasValidAnswer(body, body.isMock === true) &&
      (body.noEvidence !== true || (body.notice === null && body.waste == null)),
  })
