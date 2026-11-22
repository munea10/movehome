// 답변 피드백 상태(FR-019, NFR-003). 답변 ID별 선택·전송 상태를 메모리에만 두고 URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 서버로는 { messageId, helpful }만 보낸다. 질문·답변 본문·이미지·생활 조건은 보내지 않는다.
// - 새 대화·30분 미사용·SESSION_EXPIRED 때 상담 저장소가 clearFeedback()으로 함께 지우고, 늦게 도착한 응답은 버린다.
import { sendFeedback, isFeedbackId } from '@/api/feedback'
import { ApiError, fallbackMessage } from '@/api/errors'
import { checkSession, expireSession, touchSession } from './session'

export type FeedbackEntry = {
  helpful: boolean
  status: 'sending' | 'sent' | 'error'
  /** 접수 응답이 개발용 예시였는지. 예시라면 실제로 저장되지 않았다. */
  isMock: boolean
  error?: ApiError
}

let entries: ReadonlyMap<string, FeedbackEntry> = new Map()
const inflight = new Map<string, AbortController>()
const listeners = new Set<() => void>()

export const getFeedbackEntries = () => entries
export function subscribeFeedback(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setEntry(messageId: string, entry: FeedbackEntry) {
  entries = new Map(entries).set(messageId, entry)
  listeners.forEach((listener) => listener())
}

/** 전송 중이거나 접수된 답변에는 다시 보내지 않는다. 재시도할 수 없는 오류 뒤에도 보내지 않는다. */
export function canSubmitFeedback(entry?: FeedbackEntry): boolean {
  return entry === undefined || (entry.status === 'error' && entry.error?.retryable === true)
}

function safeError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE', 'CONFLICT', 'UNAUTHORIZED', 'FORBIDDEN']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

/** 도움됨/도움 안 됨을 보낸다. 시작했으면 true. */
export function submitFeedback(messageId: string, helpful: boolean): boolean {
  if (checkSession() || !isFeedbackId(messageId) || !canSubmitFeedback(entries.get(messageId))) return false
  const controller = new AbortController()
  inflight.set(messageId, controller)
  setEntry(messageId, { helpful, status: 'sending', isMock: false })
  touchSession()
  void run(messageId, helpful, controller)
  return true
}

async function run(messageId: string, helpful: boolean, controller: AbortController) {
  try {
    const response = await sendFeedback({ messageId, helpful }, { signal: controller.signal })
    if (inflight.get(messageId) !== controller) return // 초기화·만료 뒤 늦게 온 응답
    setEntry(messageId, { helpful, status: 'sent', isMock: response.isMock === true })
  } catch (error) {
    if (inflight.get(messageId) !== controller) return
    const failure = safeError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    setEntry(messageId, { helpful, status: 'error', isMock: false, error: failure })
  } finally {
    if (inflight.get(messageId) === controller) inflight.delete(messageId)
  }
}

/** 새 대화·만료 때 선택 상태와 진행 중인 요청을 지운다. */
export function clearFeedback() {
  for (const controller of inflight.values()) controller.abort()
  inflight.clear()
  if (entries.size === 0) return
  entries = new Map()
  listeners.forEach((listener) => listener())
}
