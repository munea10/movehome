import { apiPost, apiPostNoContent, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'
import type { ChatRequest, ChatResponse, Source } from './types'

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

const GUIDE_INTENT: Record<string, string> = { neighborhoods: 'neighborhood', benefits: 'benefit' }

/** 전용 화면 안내 응답: 해당 의도의 정해진 이동만, 결과 없음(출처는 없을 수 있음). */
function isValidGuide({ guide, intent, noEvidence, answer, sources, result }: Record<string, unknown>): boolean {
  return isString(guide) && GUIDE_INTENT[guide] === intent && noEvidence === false && isString(answer) && answer.trim().length > 0 &&
    Array.isArray(sources) && sources.every(isSource) && result === null
}

function hasValidAnswer(body: Record<string, unknown>, allowMissingSourceLink: boolean): boolean {
  const { noEvidence, answer, sources } = body
  if (!Array.isArray(sources)) return false
  if (body.guide !== undefined) return isValidGuide(body)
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

function hasValidIntentResult({ intent, noEvidence, result, guide }: Record<string, unknown>): boolean {
  if (guide !== undefined) return result === null && (intent === 'neighborhood' || intent === 'benefit')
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

export function isValidChatResponse(body: unknown): boolean {
  if (!isRecord(body) || !isString(body.messageId) || !body.messageId.trim()) return false
  const mockEnabled = isMockEnabledFor('chat')
  const validMode = mockEnabled ? body.isMock === true : body.isMock === undefined || body.isMock === false
  // 대화 식별자는 서버가 정한 형식만 받는다(없거나 null이면 이전 대화를 보내지 않는다).
  const validConversation = body.conversationId === undefined || body.conversationId === null ||
    (isString(body.conversationId) && /^[A-Za-z0-9_-]{16,64}$/.test(body.conversationId))
  const validClarify = body.clarify === undefined || (body.noEvidence === true && ['district', 'ageGroup', 'householdType', 'conditions', 'location'].includes(String(body.clarify)))
  const validReason = body.noEvidenceReason === undefined || (body.noEvidence === true && body.noEvidenceReason === 'no_source')
  const validClassifier = body.classifier === undefined || body.classifier === 'rule'
  return validMode && validConversation && validClarify && validReason && validClassifier && hasValidAnswer(body, mockEnabled) && hasValidIntentResult(body)
}

/** 새 대화: 서버에서 이전 대화 맥락(해시)을 지우고 그 대화의 진행 중 요청을 취소한다(H3). */
export const resetServerConversation = (conversationId: string, opts?: RequestOptions) =>
  apiPostNoContent('/api/chat/conversation/reset', { conversationId }, opts)

export const sendChat = (input: ChatRequest, opts?: RequestOptions) =>
  apiPost<ChatResponse>('/api/chat', input, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.text,
    validate: isValidChatResponse,
  })
