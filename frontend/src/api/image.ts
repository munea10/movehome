import { apiPostForm, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { safeHttpUrl } from './benefits'
import { isMockEnabledFor } from './mock-config'
import type { ImageChatResponse } from './types'

// ── 안내문 이미지 응답 검증(FR-012·013, AI-REQ-04). 이미지 이해(VLM)는 서버 책임이며 여기서는 형식만 확인한다. ──
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0

function isSource(value: unknown, allowMissingLink: boolean): boolean {
  if (!isRecord(value)) return false
  const { title, provider, url, baseDate } = value
  return isText(title) && isText(provider) && (baseDate === null || typeof baseDate === 'string') &&
    (url === null ? allowMissingLink : safeHttpUrl(url) !== null)
}

function isNotice(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { title, summary, deadline, items } = value
  return isText(title) && isText(summary) && (deadline === null || isText(deadline)) &&
    Array.isArray(items) && items.every(isText)
}

const isNullableText = (value: unknown) => value === null || isText(value)
const WASTE_STATUSES = ['confirmed', 'needs_check', 'unavailable', 'unclassifiable']
const WASTE_CATEGORIES = ['general', 'food', 'recyclable', 'temporary_bulk', 'unclassifiable']

function isZone(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { managementArea, targetArea, method, daysRaw, days, time, timeRaw, place, uncollectedDays, baseDate } = value
  return [managementArea, targetArea, method, daysRaw, time, timeRaw, place, uncollectedDays, baseDate].every(isNullableText) &&
    Array.isArray(days) && days.every(isText)
}

function isWaste(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { itemName, district, method, days, time, status } = value
  if (![itemName, district].every(isText) || !Array.isArray(days) || !days.every(isText) || !isNullableText(time)) return false
  // 상태가 없는 응답(Mock·이전 형식)은 배출 방법이 있어야 한다.
  if (status === undefined) return isText(method)
  if (!WASTE_STATUSES.includes(status as string) || !WASTE_CATEGORIES.includes(value.category as string)) return false
  if (![value.place, value.exceptions, value.baseDate].every((v) => v === undefined || isNullableText(v))) return false
  if (value.zones !== undefined && !(Array.isArray(value.zones) && value.zones.every(isZone))) return false
  // 확정 안내만 배출 방법·요일·시간을 확정값으로 둔다. 그 밖의 상태는 관리구역별 원문 조건만 보여 준다.
  return status === 'confirmed' ? isText(method) : method === null && days.length === 0 && time === null
}

/** 배출 규칙 자료가 없거나 분류하지 않은 물품은 출처 없이 안내만 한다. */
const wasteWithoutSource = (waste: unknown) =>
  isRecord(waste) && (waste.status === 'unavailable' || waste.status === 'unclassifiable')

export function isValidImageResponse(body: unknown): boolean {
  const mock = isMockEnabledFor('image')
  if (!isRecord(body) || !isText(body.messageId) || typeof body.masked !== 'boolean') return false
  if (body.analysisMode !== undefined && body.analysisMode !== 'local' && body.analysisMode !== 'vlm') return false
  if (!(mock ? body.isMock === true : body.isMock === undefined || body.isMock === false)) return false
  const { noEvidence, answer, sources, imageType, notice, waste } = body
  if (!['notice', 'waste', 'unknown'].includes(imageType as string) || !Array.isArray(sources)) return false
  // 인식하지 못했거나 근거가 없는 경우: 답변·결과 없이 안내만 표시한다.
  if (noEvidence === true) return answer === null && sources.length === 0 && notice === null && (waste === undefined || waste === null)
  if (noEvidence !== false || !isText(answer)) return false
  if (imageType === 'notice') {
    // 안내문 요약은 사진 자체가 근거이므로 출처 링크가 없어도 된다. 있으면 형식을 지켜야 한다.
    return isNotice(notice) && (waste === undefined || waste === null) && sources.every((source) => isSource(source, true))
  }
  // 구·군 선택이 필요한 배출 물품 응답: 아직 조회하지 않았으므로 결과·출처 없이 되묻기만 한다(UC-004 E3).
  if (body.needsDistrict === true) return imageType === 'waste' && notice === null && waste === null && sources.length === 0
  // 그 밖의 유형은 링크가 있는 출처가 필요하다(Mock은 링크 없음 허용).
  return notice === null && (imageType === 'waste' ? isWaste(waste) : waste === undefined || waste === null) &&
    sources.every((source) => isSource(source, mock)) && (mock || sources.length > 0 || wasteWithoutSource(waste))
}

/** image(필수), query·district(선택)를 담은 FormData를 보낸다. 분석 결과는 서버(현재는 Mock)가 만든다. */
export const sendImageChat = (form: FormData, opts?: RequestOptions) =>
  apiPostForm<ImageChatResponse>('/api/chat/image', form, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.image,
    validate: isValidImageResponse,
  })
