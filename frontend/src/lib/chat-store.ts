// 같은 탭에서 다른 화면으로 이동해도 상담 요청과 초안은 유지한다.
import { resetServerConversation, sendChat } from '@/api/chat'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { ChatResponse } from '@/api/types'
import { sendImageChat } from '@/api/image'
import { maskChatText } from './chat-privacy'
import { ensureServerSession } from './session-start'
import { clearFeedback } from './feedback-store'
import { DISTRICTS } from './conditions'
import { clearAttachment, effectiveDistrict, getImageState, takeAttachment, toImageReply, type ImageReply } from './image-store'
import {
  checkSession, createLineage, currentRequestSeq, newActivityFrom, registerSessionPart, touchSession, type ExpiryContext, type SessionExpiry,
} from './session'

export const MAX_QUESTION = 500 // FR-001
export { IDLE_LIMIT_MS } from './session' // NFR-003: 상담과 생활 조건이 같은 정책을 쓴다.
export const CONTEXT_TURNS = 5 // FR-005

// 현재 상담 UI는 API의 구조화된 result를 사용하지 않는다.
/** benefitLinks: 혜택 근거 답변의 혜택(3건 이하)을 상세 화면으로 잇는 ID·제목만 둔다(결과 원본은 두지 않음). */
export type ChatReply = Omit<ChatResponse, 'result'> & { benefitLinks?: { id: string; title: string }[] }

export type Turn = {
  id: number
  query: string
  status: 'pending' | 'done' | 'error'
  response?: ChatReply
  /** 사진과 함께 보낸 질문(FR-012). 결과는 imageReply에 둔다. */
  image?: boolean
  /** 배출 안내용 구·군(FR-014). 화면에는 보이지 않고 재시도·재요청에만 쓴다. */
  district?: string
  imageReply?: ImageReply
  /** 응답에 실린 대화 식별자(반영 전 잠시만 둔다) */
  conversation?: string | null
  error?: ApiError
  /** 답변·오류로 끝났을 때의 요청 순서. 이보다 나중에 보낸 요청이 만료를 알려 주면 이전 대화다. */
  settledSeq?: number
}

/** image: 사진 첨부와 함께 보낼 질문(홈에서 사진과 함께 보낸 경우). at: 홈에서 보낸 시각 */
type HomeQuestion = { id: number; text: string; at: number; image?: boolean }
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
/** 전송 중·재시도 대기 중인 사진. 상태 객체에는 넣지 않고, 성공·실패 확정·초기화·만료 때 버린다. */
let sendingFile: File | null = null
/**
 * FR-005: 서버가 정한 대화 식별자. 서버는 이 대화에서 실제로 답한 내용과 맞는 이전 대화만 쓴다.
 * 새 대화·초기화·만료·종료 때 버리며, 식별자가 없으면 이전 대화를 보내지 않는다.
 */
let conversationId: string | null = null
/** 서버가 이 대화를 받아들였는지(그 뒤에만 이전 대화를 보낸다) */
let confirmed = false
/** 새 대화의 식별자를 첫 질문 전에 이 탭이 정한다. 첫 응답 전에도 '새 대화'로 서버에서 취소할 수 있게(H3). */
const newConversationId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'[b & 63]).join('')
const listeners = new Set<() => void>()

export const getChatState = () => state
export function subscribeChat(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

const lineage = createLineage()
function setState(next: ChatState) {
  state = next
  lineage.note({ draft: state.draft })
  listeners.forEach((listener) => listener())
}

function updateTurn(id: number, patch: Partial<Turn>) {
  setState({ ...state, turns: state.turns.map((turn) => turn.id === id ? { ...turn, ...patch } : turn) })
}

function hasSessionData() {
  return state.turns.length > 0 || state.draft !== '' || state.homeQuestions.length > 0 || incoming !== undefined
}

/** 세션 만료를 확인한다. 이 상담에 지울 데이터가 있었고 실제로 지웠을 때만 true. */
export function checkChatIdle(): boolean {
  const had = hasSessionData()
  return checkSession() && had
}

const recordActivity = touchSession
type ChatCapture = { draft: string; turns: Set<number>; home: Set<number>; incoming: number | null }
const unregister = registerSessionPart({
  hasData: hasSessionData,
  expire: expireChat,
  capture: (): ChatCapture => (lineage.start({ draft: state.draft }), { draft: state.draft, turns: new Set(state.turns.map((t) => t.id)), home: new Set(state.homeQuestions.map((q) => q.id)), incoming: incoming?.id ?? null }),
  expireCaptured: (value) => {
    const captured = value as ChatCapture
    // 종료 시작 때 있던 대화·홈 질문과, 그때 초안을 고친 입력은 지운다. 그 뒤 새로 쓴 독립 초안·질문은 남긴다.
    const turns = state.turns.filter((t) => !captured.turns.has(t.id))
    if (turns.length !== state.turns.length) {
      inflight?.abort()
      inflight = null
      sendingFile = null
      conversationId = null
      confirmed = false
    }
    if (incoming && incoming.id === captured.incoming) incoming = undefined
    const draft = lineage.carries({ draft: state.draft }) ? '' : state.draft // 종료 시작 뒤 비운 적 없이 이어 고친 초안은 지운다
    clearFeedback()
    setState({ ...state, turns, draft, homeQuestions: state.homeQuestions.filter((q) => !captured.home.has(q.id)), notice: 'session-expired', revision: state.revision + 1 })
  },
})
import.meta.hot?.dispose(unregister)

export function validateQuestion(text: string): 'empty' | 'too-long' | null {
  if (text.length > MAX_QUESTION) return 'too-long'
  return text.trim().length === 0 ? 'empty' : null
}

export function setChatDraft(draft: string) {
  if (checkChatIdle()) return
  setState({ ...state, draft })
  recordActivity()
}

export function stageHomeQuestion(text: string, withImage = false): boolean {
  if (validateQuestion(text)) return false
  checkChatIdle()
  incoming = { id: nextId++, text: maskChatText(text.trim()), at: Date.now(), ...(withImage ? { image: true } : {}) }
  recordActivity()
  return true
}

/** 초안이나 대기 중인 요청이 있으면 홈 질문을 별도로 보관한다. */
export function acceptHomeQuestion(): boolean {
  if (checkChatIdle() || !incoming) return false
  const question = incoming
  // 사진이 함께 있는 질문은 자동으로 보내지 않고, 사용자가 확인한 뒤 보낸다.
  const sent = !question.image && state.draft === '' && state.homeQuestions.length === 0 && askChat(question.text)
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
  if (from === 'draft' && state.draft !== text) return false
  sendingFile = null // 새 질문을 하면 구·군을 기다리던 사진은 더 쓰지 않는다.
  const turn: Turn = { id: nextId++, query: maskChatText(text.trim()), status: 'pending' }
  startTurn(turn, {
    ...state,
    turns: [...state.turns, turn],
    draft: from === 'draft' ? '' : state.draft,
    notice: null,
  })
  return true
}

/** 사진을 첨부해 질문한다. 질문 문장은 비워도 된다(안내문 요약 요청). */
export function askImage(text: string, from: 'draft' | 'suggestion' = 'suggestion'): boolean {
  if (checkChatIdle() || inflight || getImageState().checking || text.length > MAX_QUESTION) return false
  if (from === 'draft' && state.draft !== text) return false
  const district = effectiveDistrict() // takeAttachment가 선택값을 비우기 전에 읽는다.
  const file = takeAttachment()
  if (!file) return false
  sendingFile = file
  const turn: Turn = { id: nextId++, query: maskChatText(text.trim()), status: 'pending', image: true, ...(district ? { district } : {}) }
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
  if (!question || !(question.image ? askImage(question.text) : askChat(question.text))) return false
  dismissHomeQuestion(id)
  return true
}

export function isRetryableTurn(turn?: Turn): boolean {
  // 사진 질문은 재전송할 사진이 남아 있을 때만 다시 시도할 수 있다.
  return turn?.status === 'error' && turn.error?.retryable === true && (!turn.image || sendingFile !== null)
}

export function retryChat(turnId: number): boolean {
  if (checkChatIdle() || inflight) return false
  const turn = state.turns.at(-1)
  if (!turn || turn.id !== turnId || !isRetryableTurn(turn)) return false
  const pending: Turn = { ...turn, status: 'pending', error: undefined, settledSeq: undefined }
  startTurn(pending, { ...state, turns: [...state.turns.slice(0, -1), pending] })
  return true
}

/** 배출 물품 사진인데 구·군이 없어 되묻는 마지막 턴이면, 구·군을 골라 같은 사진으로 다시 안내받을 수 있다(UC-004 E3). */
export function canChooseDistrict(turn?: Turn): boolean {
  return turn?.image === true && turn.status === 'done' && turn.imageReply?.needsDistrict === true &&
    sendingFile !== null && state.turns.at(-1)?.id === turn.id
}

export function chooseDistrict(turnId: number, district: string): boolean {
  if (checkChatIdle() || inflight) return false
  const turn = state.turns.at(-1)
  if (!turn || turn.id !== turnId || !canChooseDistrict(turn) || !(DISTRICTS as readonly string[]).includes(district)) return false
  const pending: Turn = { ...turn, status: 'pending', imageReply: undefined, district }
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
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'NO_EVIDENCE', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE', 'CANCELLED']
  // 세션 만료·취소로 처리되지 못한 질문은 남겨 두고, 사용자가 직접 다시 보낼 수 있게 한다(자동으로 다시 보내지 않음).
  const unsent = code === 'SESSION_EXPIRED' || code === 'ABORTED' || code === 'CANCELLED'
  const retryable = unsent || (error instanceof ApiError && error.retryable && !blocked.includes(code))
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

function safeReply(response: ChatResponse): ChatReply {
  return {
    messageId: response.messageId, // 피드백(FR-019)에만 쓰는 답변 ID
    intent: response.intent,
    noEvidence: response.noEvidence,
    ...(response.clarify ? { clarify: response.clarify } : {}),
    ...(response.noEvidenceReason === 'no_source' ? { noEvidenceReason: 'no_source' as const } : {}),
    ...(response.classifier === 'rule' ? { classifier: 'rule' as const } : {}),
    ...(response.guide ? { guide: response.guide } : {}),
    ...(response.intent === 'benefit' && response.result && response.result.items.length <= 3
      ? { benefitLinks: response.result.items.map((item) => ({ id: item.id, title: maskChatText(item.title) })) }
      : {}),
    isMock: response.isMock,
    answer: response.answer === null ? null : maskChatText(response.answer),
    sources: response.sources.map((source) => ({
      ...source,
      title: maskChatText(source.title),
      provider: maskChatText(source.provider),
    })),
  }
}

async function requestImage(turn: Turn, file: File, signal: AbortSignal) {
  const form = new FormData()
  // 파일명에 개인정보가 있을 수 있어 익명 이름으로 보낸다.
  form.append('image', file, file.type === 'image/png' ? 'upload.png' : 'upload.jpg')
  if (turn.query) form.append('query', turn.query)
  if (turn.district) form.append('district', turn.district)
  // 사진 분석도 이 대화에 묶는다(이미지 세션 취소): '새 대화'·세션 종료·만료 때 서버가 분석을 취소하고 늦은 결과를 돌려주지 않는다.
  const headers: Record<string, string> = conversationId ? { 'X-MoveHome-Conversation': conversationId } : {}
  return toImageReply(await sendImageChat(form, { signal, headers }))
}

async function run(turn: Turn, controller: AbortController) {
  try {
    let patch: Partial<Turn>
    if (turn.image) {
      if (!sendingFile) throw new ApiError(0, 'UNKNOWN', fallbackMessage('UNKNOWN'))
      if (conversationId === null) {
        conversationId = newConversationId()
        confirmed = false
      }
      // 분석이 취소 가능한 서버 세션에 묶이도록 업로드 전에 시작 성공을 확인한다.
      await ensureServerSession(controller.signal)
      if (inflight !== controller || checkChatIdle() || !sendingFile) return
      patch = { status: 'done', imageReply: await requestImage(turn, sendingFile, controller.signal) }
    } else {
      // 대화 식별자는 서버 세션에 묶인다. 첫 질문 전에 익명 세션을 연다(생활 조건 저장과 무관, FR-005).
      if (conversationId === null) {
        conversationId = newConversationId()
        confirmed = false
      }
      await ensureServerSession(controller.signal)
      if (inflight !== controller || checkChatIdle()) return
      const response = await sendChat({ query: turn.query, ...historyBody() }, { signal: controller.signal })
      patch = { status: 'done', response: safeReply(response), conversation: response.conversationId ?? null }
    }
    if (inflight !== controller || checkChatIdle()) return
    // 새 대화·만료 뒤 늦게 도착한 응답은 위에서 버려지므로 그 식별자도 반영되지 않는다.
    if (!turn.image) {
      // 서버가 같은 식별자를 돌려주면 이 대화가 서버에 있다. 세션이 없어 null이면 다음 질문도 이전 대화 없이 보낸다.
      confirmed = patch.conversation !== null && patch.conversation === conversationId
    }
    delete patch.conversation
    // 분석이 끝났으므로 사진을 버린다. 구·군을 고르면 같은 사진으로 다시 안내해야 하는 경우에만 남긴다.
    if (turn.image && !patch.imageReply?.needsDistrict) sendingFile = null
    updateTurn(turn.id, { ...patch, settledSeq: currentRequestSeq() })
  } catch (error) {
    if (inflight !== controller || checkChatIdle()) return
    // SESSION_EXPIRED면 공통 만료 처리가 이전 대화를 이미 지웠고, 이 질문만 남아 있다.
    const failure = safeError(error)
    if (turn.image && !failure.retryable) sendingFile = null
    updateTurn(turn.id, { status: 'error', error: failure, settledSeq: currentRequestSeq() })
  } finally {
    if (inflight === controller) inflight = null
  }
}

/**
 * 세션 만료·종료로 상담을 지운다.
 * 서버 만료를 알려 준 요청을 보낼 때 아직 끝나지 않았던 질문과, 그 세션 이후 홈에서 보낸 질문은 새 활동이므로 남긴다.
 * 그 전에 끝난 대화와 보내지 않은 초안은 지운다.
 */
function expireChat(notice: SessionExpiry, { ended, sentSeq }: ExpiryContext) {
  const keepNew = notice === 'session-expired' && !ended
  const turns = state.turns.filter((turn) => keepNew && (turn.status === 'pending' || (turn.settledSeq ?? -1) >= sentSeq))
  const isNew = (question: HomeQuestion) => keepNew && question.at >= newActivityFrom()
  const homeQuestions = state.homeQuestions.filter(isNew)
  const staged = incoming && isNew(incoming) ? incoming : undefined
  if (turns.length === 0 && homeQuestions.length === 0 && !staged) {
    clearChat(notice)
    return
  }
  incoming = staged
  // 마지막 질문을 남기면 진행 중인 요청과 다시 보낼 사진도 남긴다.
  if (turns.at(-1)?.id !== state.turns.at(-1)?.id || turns.length === 0) {
    inflight?.abort()
    inflight = null
    sendingFile = null
  }
  conversationId = null // 이전 세션의 대화는 이어 갈 수 없다.
  confirmed = false
  clearFeedback()
  setState({ turns, draft: '', homeQuestions, notice, revision: state.revision + 1 })
}

function clearChat(notice: ChatNotice) {
  conversationId = null
  confirmed = false
  const controller = inflight
  inflight = null
  controller?.abort()
  sendingFile = null
  incoming = undefined
  clearFeedback()
  setState({ turns: [], draft: '', homeQuestions: [], notice, revision: state.revision + 1 })
}

export function resetChat() {
  if (checkSession()) return
  clearAttachment() // 첨부한 사진도 함께 지운다.
  // 새 대화: 서버에서도 이전 대화를 바로 무효로 한다(그 대화의 진행 중 요청도 취소). 실패해도 이 탭은 이전 식별자를 다시 보내지 않는다.
  const previous = conversationId
  if (previous) void resetServerConversation(previous).catch(() => undefined)
  if (!hasSessionData()) return
  clearChat(null)
  touchSession()
}

/** 이어지는 질문에 쓸 최근 대화. 마스킹한 값만 보내며, 만료·새 대화로 지운 내용은 들어가지 않는다. */
const MAX_CONTEXT_ANSWER = 1000
function historyBody() {
  if (conversationId === null) return {}
  if (!confirmed) return { conversationId }
  const history = recentContext().map(({ query, answer }) => ({ query, answer: answer?.slice(0, MAX_CONTEXT_ANSWER) ?? null }))
  return history.length > 0 ? { history, conversationId } : { conversationId }
}

/** FR-005: 현재 화면에 남아 있는 끝난 질문·답변(사진 질문 제외) */
export function recentContext(limit = CONTEXT_TURNS) {
  return state.turns
    .filter((turn) => turn.status === 'done' && turn.response)
    .slice(-limit)
    .map((turn) => ({ query: turn.query, answer: turn.response?.answer ?? null }))
}
