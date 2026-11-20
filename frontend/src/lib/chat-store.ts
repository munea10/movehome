// 같은 탭에서 다른 화면으로 이동해도 상담 요청과 초안은 유지한다.
import { sendChat } from '@/api/chat'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { ChatResponse } from '@/api/types'
import { maskChatText } from './chat-privacy'
import { clearPendingAsk } from './pending-ask'

export const MAX_QUESTION = 500 // FR-001
export const IDLE_LIMIT_MS = 30 * 60 * 1000 // NFR-003
export const CONTEXT_TURNS = 5 // FR-005

// 현재 상담 UI는 API의 구조화된 result를 사용하지 않는다.
export type ChatReply = Omit<ChatResponse, 'result' | 'messageId'>

export type Turn = {
  id: number
  query: string
  status: 'pending' | 'done' | 'error'
  response?: ChatReply
  error?: ApiError
}

type HomeQuestion = { id: number; text: string }
export type ChatNotice = 'idle' | 'session-expired' | null
type ChatState = {
  turns: readonly Turn[]
  draft: string
  homeQuestions: readonly HomeQuestion[]
  notice: ChatNotice
  revision: number
}

let state: ChatState = { turns: [], draft: '', homeQuestions: [], notice: null, revision: 0 }
let nextId = 1
let incoming: HomeQuestion | undefined
let inflight: AbortController | null = null
let lastActivity = Date.now()
let idleTimer: ReturnType<typeof setTimeout> | undefined
const listeners = new Set<() => void>()

export const getChatState = () => state
export function subscribeChat(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: ChatState) {
  state = next
  listeners.forEach((listener) => listener())
}

function updateTurn(id: number, patch: Partial<Turn>) {
  setState({ ...state, turns: state.turns.map((turn) => turn.id === id ? { ...turn, ...patch } : turn) })
}

function hasSessionData() {
  return state.turns.length > 0 || state.draft !== '' || state.homeQuestions.length > 0 || incoming !== undefined
}

function scheduleIdleCheck() {
  clearTimeout(idleTimer)
  if (hasSessionData()) {
    idleTimer = setTimeout(checkChatIdle, Math.max(0, lastActivity + IDLE_LIMIT_MS - Date.now()))
  }
}

export function checkChatIdle(): boolean {
  if (hasSessionData() && Date.now() - lastActivity >= IDLE_LIMIT_MS) {
    resetChat('idle')
    return true
  }
  scheduleIdleCheck()
  return false
}

function recordActivity() {
  lastActivity = Date.now()
  scheduleIdleCheck()
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') checkChatIdle()
  })
  window.addEventListener('pageshow', checkChatIdle)
}

export function validateQuestion(text: string): 'empty' | 'too-long' | null {
  if (text.length > MAX_QUESTION) return 'too-long'
  return text.trim().length === 0 ? 'empty' : null
}

export function setChatDraft(draft: string) {
  if (checkChatIdle()) return
  setState({ ...state, draft })
  recordActivity()
}

export function stageHomeQuestion(text: string): boolean {
  if (validateQuestion(text)) return false
  checkChatIdle()
  incoming = { id: nextId++, text: maskChatText(text.trim()) }
  recordActivity()
  return true
}

/** 초안이나 대기 중인 요청이 있으면 홈 질문을 별도로 보관한다. */
export function acceptHomeQuestion(): boolean {
  if (checkChatIdle() || !incoming) return false
  const question = incoming
  const sent = state.draft === '' && state.homeQuestions.length === 0 && askChat(question.text)
  if (!sent) setState({ ...state, homeQuestions: [...state.homeQuestions, question] })
  incoming = undefined
  return sent
}

export function dismissHomeQuestion(id: number) {
  if (checkChatIdle()) return
  setState({ ...state, homeQuestions: state.homeQuestions.filter((question) => question.id !== id) })
  recordActivity()
}

export function askChat(text: string, from: 'draft' | 'suggestion' = 'suggestion'): boolean {
  if (checkChatIdle() || inflight || validateQuestion(text)) return false
  const turn: Turn = { id: nextId++, query: maskChatText(text.trim()), status: 'pending' }
  startTurn(turn, {
    ...state,
    turns: [...state.turns, turn],
    draft: from === 'draft' ? '' : state.draft,
    notice: null,
  })
  return true
}

export function sendHomeQuestion(id: number): boolean {
  if (checkChatIdle() || inflight) return false
  const question = state.homeQuestions.find((item) => item.id === id)
  if (!question || !askChat(question.text)) return false
  dismissHomeQuestion(id)
  return true
}

export function isRetryableTurn(turn?: Turn): boolean {
  return turn?.status === 'error' && turn.error?.retryable === true
}

export function retryChat(turnId: number): boolean {
  if (checkChatIdle() || inflight) return false
  const turn = state.turns.at(-1)
  if (!turn || turn.id !== turnId || !isRetryableTurn(turn)) return false
  const pending: Turn = { ...turn, status: 'pending', error: undefined }
  startTurn(pending, { ...state, turns: [...state.turns.slice(0, -1), pending] })
  return true
}

function startTurn(turn: Turn, next: ChatState) {
  const controller = new AbortController()
  inflight = controller
  setState(next)
  recordActivity()
  void run(turn, controller)
}

function safeError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'NO_EVIDENCE', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

function safeReply(response: ChatResponse): ChatReply {
  return {
    intent: response.intent,
    noEvidence: response.noEvidence,
    isMock: response.isMock,
    answer: response.answer === null ? null : maskChatText(response.answer),
    sources: response.sources.map((source) => ({
      ...source,
      title: maskChatText(source.title),
      provider: maskChatText(source.provider),
    })),
  }
}

async function run(turn: Turn, controller: AbortController) {
  try {
    const response = await sendChat({ query: turn.query }, { signal: controller.signal })
    if (inflight !== controller || checkChatIdle()) return
    updateTurn(turn.id, { status: 'done', response: safeReply(response) })
  } catch (error) {
    if (inflight !== controller || checkChatIdle()) return
    const failure = safeError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      resetChat('session-expired')
      return
    }
    updateTurn(turn.id, { status: 'error', error: failure })
  } finally {
    if (inflight === controller) inflight = null
  }
}

export function resetChat(notice: ChatNotice = null) {
  const controller = inflight
  inflight = null
  controller?.abort()
  clearTimeout(idleTimer)
  incoming = undefined
  clearPendingAsk()
  setState({ turns: [], draft: '', homeQuestions: [], notice, revision: state.revision + 1 })
}

/** FR-005 준비. 전송 방식 합의 전에는 API 본문에 추가하지 않는다. */
export function recentContext(limit = CONTEXT_TURNS) {
  return state.turns
    .filter((turn) => turn.status === 'done' && turn.response)
    .slice(-limit)
    .map((turn) => ({ query: turn.query, answer: turn.response?.answer ?? null }))
}
