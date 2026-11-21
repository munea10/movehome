// 안내문 사진 첨부 상태(FR-012, NFR-003). 상담 입력창과 홈 입력창이 함께 쓴다.
// - 첨부한 사진과 미리보기 Object URL을 메모리에만 두고 URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 공통 세션(lib/session.ts)에 등록되어 30분 미사용·SESSION_EXPIRED 때 사진과 미리보기 URL을 해제한다.
// - 전송은 상담 저장소(chat-store)가 맡는다. 전송하면 takeAttachment로 사진을 꺼내 이 상태에서는 지운다.
import type { ImageChatResponse, NoticeSummary, Source } from '@/api/types'
import { maskChatText } from './chat-privacy'
import { checkImageFile, IMAGE_ERROR_TEXT } from './image-upload'
import { checkSession, registerSessionPart, touchSession } from './session'

type ImageState = {
  attachment: File | null
  /** 첨부 사진의 미리보기 Object URL. 첨부가 사라지면 반드시 해제한다. */
  previewUrl: string | null
  attachError: string | null
  checking: boolean
  revision: number
}

const initial = (revision: number): ImageState => ({ attachment: null, previewUrl: null, attachError: null, checking: false, revision })

let state = initial(0)
let attachToken = 0
const listeners = new Set<() => void>()

export const getImageState = () => state
export function subscribeImage(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: ImageState) {
  state = next
  listeners.forEach((listener) => listener())
}

/** 첨부가 바뀌면 이전 미리보기 URL을 해제하고, 새 첨부의 URL을 만든다. */
function withAttachment(base: ImageState, file: File | null): ImageState {
  if (base.previewUrl) URL.revokeObjectURL(base.previewUrl)
  return { ...base, attachment: file, previewUrl: file ? URL.createObjectURL(file) : null }
}

function clear() {
  attachToken++
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl)
  setState(initial(state.revision + 1))
}

const hasData = () => state.attachment !== null || state.checking
const unregister = registerSessionPart({ hasData, expire: clear })
import.meta.hot?.dispose(unregister)

/** 사진을 검사한 뒤 첨부한다. 검사에 실패하면 기존 첨부를 유지하고 사유만 알린다. */
export async function attachImage(file: File) {
  if (checkSession()) return
  const revision = state.revision
  const token = ++attachToken
  setState({ ...state, checking: true, attachError: null })
  const problem = await checkImageFile(file)
  if (revision !== state.revision || token !== attachToken) return // 초기화·만료·더 새로운 선택이 있었음
  if (problem) {
    setState({ ...state, checking: false, attachError: IMAGE_ERROR_TEXT[problem] })
    return
  }
  setState({ ...withAttachment(state, file), checking: false, attachError: null })
  touchSession()
}

export function removeAttachment() {
  if (checkSession()) return
  attachToken++
  setState({ ...withAttachment(state, null), attachError: null, checking: false })
  touchSession()
}

/** 전송을 위해 사진을 꺼낸다. 이 상태에서는 사진과 미리보기 URL을 지운다. */
export function takeAttachment(): File | null {
  const file = state.attachment
  if (!file) return null
  setState({ ...withAttachment(state, null), attachError: null })
  return file
}

/** 대화 초기화 때 첨부도 함께 정리한다. */
export function clearAttachment() {
  if (hasData()) clear()
}

// ── 분석 결과(화면 보관용) ────────────────────────────────
/** 화면에 보관하는 결과. 응답 원본 대신 표시에 필요한 값만, 번호 형식은 가려서 둔다. */
export type ImageReply = {
  imageType: ImageChatResponse['imageType']
  noEvidence: boolean
  isMock: boolean
  answer: string | null
  notice: NoticeSummary | null
  sources: Source[]
}

export function toImageReply(response: ImageChatResponse): ImageReply {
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
