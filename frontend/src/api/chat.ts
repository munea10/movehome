import { apiPost, apiPostForm, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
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

function hasValidAnswer(body: Record<string, unknown>): boolean {
  const { noEvidence, answer, sources, isMock } = body
  if (!Array.isArray(sources)) return false
  if (noEvidence === true) return answer === null && sources.length === 0
  return noEvidence === false && typeof answer === 'string' && answer.trim().length > 0 &&
    sources.every(isSource) && (isMock === true || sources.some((source) => typeof source.url === 'string'))
}

export const sendChat = (input: ChatRequest, opts?: RequestOptions) =>
  apiPost<ChatResponse>('/api/chat', input, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.text,
    validate: (body) => isRecord(body) && hasValidAnswer(body) &&
      (body.noEvidence !== true || body.result === null),
  })

/** image와 선택 필드 query, district를 담은 FormData를 전송한다. */
export const sendImageChat = (form: FormData, opts?: RequestOptions) =>
  apiPostForm<ImageChatResponse>('/api/chat/image', form, {
    ...opts,
    validate: (body) => isRecord(body) && hasValidAnswer(body) &&
      (body.noEvidence !== true || (body.notice === null && body.waste == null)),
  })
