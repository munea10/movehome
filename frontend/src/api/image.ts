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

function isWaste(value: unknown): boolean {
  if (!isRecord(value)) return false
  const { itemName, district, method, days, time } = value
  return [itemName, district, method].every(isText) && Array.isArray(days) && days.every(isText) && (time === null || isText(time))
}

function isValidImageResponse(body: unknown): boolean {
  const mock = isMockEnabledFor('image')
  if (!isRecord(body) || !isText(body.messageId) || typeof body.masked !== 'boolean') return false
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
    sources.every((source) => isSource(source, mock)) && (mock || sources.length > 0)
}

/** image(필수), query·district(선택)를 담은 FormData를 보낸다. 분석 결과는 서버(현재는 Mock)가 만든다. */
export const sendImageChat = (form: FormData, opts?: RequestOptions) =>
  apiPostForm<ImageChatResponse>('/api/chat/image', form, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.image,
    validate: isValidImageResponse,
  })
