// 안내문 사진 질문 상태(FR-012·013, NFR-003, AI-REQ-03).
// - 사진·질문·결과는 메모리에만 둔다. URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 사진은 요청을 보내면 화면 상태에서 빼고, 재시도에 필요한 동안만 보관하다가 성공·실패 확정·초기화·만료 때 버린다.
// - 서버로는 익명 파일명으로 보내고, 질문과 결과 문구는 번호 형식을 가린 값만 보관한다.
import { sendImageChat } from '@/api/image'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { ImageChatResponse, NoticeSummary, Source } from '@/api/types'
import { MAX_QUESTION } from './chat-store'
import { maskChatText } from './chat-privacy'
import { checkImageFile, IMAGE_ERROR_TEXT } from './image-upload'
import { consumePendingAsk } from './pending-ask'
import { checkSession, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

/** 화면에 보관하는 결과. 응답 원본 대신 표시에 필요한 값만, 번호 형식은 가려서 둔다. */
export type ImageReply = {
  imageType: ImageChatResponse['imageType']
  noEvidence: boolean
  isMock: boolean
  answer: string | null
  notice: NoticeSummary | null
  sources: Source[]
}

export type ImageTurn = {
  id: number
  query: string
  status: 'pending' | 'done' | 'error'
  reply?: ImageReply
  error?: ApiError
}

export type ImageNotice = SessionExpiry | null
type ImageState = {
  draft: string
  attachment: File | null
  /** 첨부 사진의 미리보기 Object URL. 첨부가 사라지면 반드시 해제한다. */
  previewUrl: string | null
  attachError: string | null
  checking: boolean
  turns: readonly ImageTurn[]
  /** 홈에서 가져온 사진이 있는지(안내 문구용) */
  fromHome: boolean
  notice: ImageNotice
  revision: number
}

const initial = (notice: ImageNotice, revision: number): ImageState =>
  ({ draft: '', attachment: null, previewUrl: null, attachError: null, checking: false, turns: [], fromHome: false, notice, revision })

let state = initial(null, 0)
let nextId = 1
let attachToken = 0
let inflight: AbortController | null = null
/** 전송 중·재시도 대기 중인 사진. 상태 객체에는 넣지 않는다. */
let sendingFile: File | null = null
const listeners = new Set<() => void>()

export const getImageState = () => state
export function subscribeImage(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** 첨부가 바뀌면 이전 미리보기 URL을 해제하고, 새 첨부의 URL을 만든다. */
function withAttachment(base: ImageState, file: File | null): ImageState {
  if (base.previewUrl) URL.revokeObjectURL(base.previewUrl)
  return { ...base, attachment: file, previewUrl: file ? URL.createObjectURL(file) : null }
}

function setState(next: ImageState) {
  state = next
  listeners.forEach((listener) => listener())
}

const hasData = () => state.draft !== '' || state.attachment !== null || state.checking || state.turns.length > 0 || sendingFile !== null

function clear(notice: ImageNotice) {
  const controller = inflight
  inflight = null
  controller?.abort()
  sendingFile = null
  attachToken++
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl)
  setState(initial(notice, state.revision + 1))
}

const unregister = registerSessionPart({ hasData, expire: clear })
import.meta.hot?.dispose(unregister)

export const isImageBusy = () => state.turns.at(-1)?.status === 'pending'

export function setImageDraft(draft: string) {
  if (checkSession()) return
  setState({ ...state, draft })
  touchSession()
}

/** 사진을 검사한 뒤 첨부한다. 검사에 실패하면 기존 첨부를 유지하고 사유만 알린다. */
export async function attachImage(file: File, fromHome = false) {
  if (checkSession() || isImageBusy()) return
  const revision = state.revision
  const token = ++attachToken
  setState({ ...state, checking: true, attachError: null })
  const problem = await checkImageFile(file)
  if (revision !== state.revision || token !== attachToken) return // 초기화·만료·더 새로운 선택이 있었음
  if (problem) {
    setState({ ...state, checking: false, attachError: IMAGE_ERROR_TEXT[problem] })
    return
  }
  setState({ ...withAttachment(state, file), checking: false, attachError: null, fromHome })
  touchSession()
}

export function removeAttachment() {
  if (checkSession()) return
  attachToken++
  setState({ ...withAttachment(state, null), attachError: null, checking: false, fromHome: false })
  touchSession()
}

/** 홈에서 넘어온 질문과 사진을 한 번만 가져온다. 자동으로 보내지 않고 사용자가 확인하도록 첨부만 한다. */
export function importPendingAsk() {
  const pending = consumePendingAsk()
  if (!pending) return
  if (pending.question) setImageDraft(pending.question.slice(0, MAX_QUESTION))
  if (pending.image) void attachImage(pending.image, true)
}

export type SendOutcome = { kind: 'started' } | { kind: 'busy' } | { kind: 'no-image' } | { kind: 'too-long' }

export function sendImage(): SendOutcome {
  checkSession()
  const file = state.attachment
  if (isImageBusy() || inflight || state.checking) return { kind: 'busy' }
  if (!file) return { kind: 'no-image' }
  if (state.draft.length > MAX_QUESTION) return { kind: 'too-long' }
  const turn: ImageTurn = { id: nextId++, query: maskChatText(state.draft.trim()), status: 'pending' }
  sendingFile = file
  setState({ ...withAttachment(state, null), turns: [...state.turns, turn], draft: '', attachError: null, fromHome: false, notice: null })
  touchSession()
  start(turn)
  return { kind: 'started' }
}

export const isRetryableImageTurn = (turn?: ImageTurn) =>
  turn?.status === 'error' && turn.error?.retryable === true && sendingFile !== null

export function retryImage(id: number): boolean {
  if (checkSession() || inflight) return false
  const turn = state.turns.at(-1)
  if (!turn || turn.id !== id || !isRetryableImageTurn(turn)) return false
  const pending: ImageTurn = { ...turn, status: 'pending', error: undefined }
  setState({ ...state, turns: [...state.turns.slice(0, -1), pending] })
  touchSession()
  start(pending)
  return true
}

function updateTurn(id: number, patch: Partial<ImageTurn>) {
  setState({ ...state, turns: state.turns.map((turn) => (turn.id === id ? { ...turn, ...patch } : turn)) })
}

/** 서버 메시지는 입력·사진 내용을 되풀이할 수 있어 코드별 고정 문구만 보여 준다. */
function safeError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

function toReply(response: ImageChatResponse): ImageReply {
  const mask = (text: string) => maskChatText(text)
  return {
    imageType: response.imageType,
    noEvidence: response.noEvidence,
    isMock: response.isMock === true,
    answer: response.answer === null ? null : mask(response.answer),
    notice: response.notice && {
      title: mask(response.notice.title),
      summary: mask(response.notice.summary),
      deadline: response.notice.deadline === null ? null : mask(response.notice.deadline),
      items: response.notice.items.map(mask),
    },
    sources: response.sources.map((source) => ({ ...source, title: mask(source.title), provider: mask(source.provider) })),
  }
}

function start(turn: ImageTurn) {
  const file = sendingFile
  if (!file) return
  const controller = new AbortController()
  inflight = controller
  void run(turn, file, controller)
}

async function run(turn: ImageTurn, file: File, controller: AbortController) {
  try {
    const form = new FormData()
    // 파일명에 개인정보가 있을 수 있어 익명 이름으로 보낸다.
    form.append('image', file, file.type === 'image/png' ? 'upload.png' : 'upload.jpg')
    if (turn.query) form.append('query', turn.query)
    const response = await sendImageChat(form, { signal: controller.signal })
    // 취소됐거나 세션이 만료된 뒤에 도착한 응답은 버린다.
    if (inflight !== controller || checkSession()) return
    sendingFile = null // 분석이 끝났으므로 사진을 버린다.
    updateTurn(turn.id, { status: 'done', reply: toReply(response) })
  } catch (error) {
    if (inflight !== controller || checkSession()) return
    const failure = safeError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    if (!failure.retryable) sendingFile = null
    updateTurn(turn.id, { status: 'error', error: failure })
  } finally {
    if (inflight === controller) inflight = null
  }
}

/** 새로 시작: 사진·질문·결과·진행 중 요청을 모두 지운다. */
export function resetImage() {
  if (checkSession() || !hasData()) return
  clear(null)
  touchSession()
}
