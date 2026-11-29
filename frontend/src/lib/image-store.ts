// 안내문 사진 첨부 상태(FR-012, NFR-003). 상담 입력창과 홈 입력창이 함께 쓴다.
// - 첨부한 사진과 미리보기 Object URL을 메모리에만 두고 URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 공통 세션(lib/session.ts)에 등록되어 30분 미사용·SESSION_EXPIRED 때 사진과 미리보기 URL을 해제한다.
// - 전송은 상담 저장소(chat-store)가 맡는다. 전송하면 takeAttachment로 사진을 꺼내 이 상태에서는 지운다.
import type { ImageChatResponse, NoticeSummary, Source, WasteGuide } from '@/api/types'
import { getConditionsState } from './conditions-store'
import { maskChatText } from './chat-privacy'
import { checkImageFile, IMAGE_ERROR_TEXT } from './image-upload'
import { checkSession, newActivityFrom, registerSessionPart, touchSession, type ExpiryContext, type SessionExpiry } from './session'

type ImageState = {
  attachment: File | null
  /** 첨부 사진의 미리보기 Object URL. 첨부가 사라지면 반드시 해제한다. */
  previewUrl: string | null
  attachError: string | null
  checking: boolean
  /** 배출 안내용 구·군. null이면 선택하지 않은 것이며, 저장된 생활 조건의 구·군이 있으면 그 값을 쓴다. */
  district: string | null
  revision: number
}

const initial = (revision: number): ImageState => ({ attachment: null, previewUrl: null, attachError: null, checking: false, district: null, revision })

let state = initial(0)
let attachToken = 0
/** 첨부한 사진을 홈에서 보낸 시각(아직 상담에서 전송하지 않음) */
let sentFromHomeAt: number | null = null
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
  sentFromHomeAt = null
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl)
  setState(initial(state.revision + 1))
}

const hasData = () => state.attachment !== null || state.checking || state.district !== null
/** 홈에서 보낸 사진이 만료된 세션 이후의 것이면 새 질문이므로 남긴다. */
function expire(reason: SessionExpiry, { ended }: ExpiryContext) {
  if (reason === 'session-expired' && !ended && state.attachment && sentFromHomeAt !== null && sentFromHomeAt >= newActivityFrom()) return
  clear()
}

/** 홈에서 사진과 함께 질문을 보냄(사진은 상담 화면에서 사용자가 확인한 뒤 전송한다). */
export function markAttachmentSentFromHome() {
  sentFromHomeAt = state.attachment ? Date.now() : null
}

const unregister = registerSessionPart({ hasData, expire })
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
  sentFromHomeAt = null
  setState({ ...withAttachment(state, file), checking: false, attachError: null })
  touchSession()
}

export function removeAttachment() {
  if (checkSession()) return
  attachToken++
  setState({ ...withAttachment(state, null), attachError: null, checking: false, district: null })
  touchSession()
}

/** 배출 안내용 구·군을 고른다. 빈 문자열은 '선택 안 함'(저장된 생활 조건 값도 쓰지 않음). */
export function setImageDistrict(district: string) {
  if (checkSession()) return
  setState({ ...state, district })
  touchSession()
}

/** 사진 질문에 실을 구·군. 직접 고른 값 → 저장된 생활 조건의 구·군(읽기만 함) 순서. 없으면 빈 문자열. */
export const effectiveDistrict = (district = state.district) => district ?? getConditionsState().saved?.district ?? ''

/** 전송을 위해 사진을 꺼낸다. 이 상태에서는 사진과 미리보기 URL을 지운다. */
export function takeAttachment(): File | null {
  const file = state.attachment
  if (!file) return null
  setState({ ...withAttachment(state, null), attachError: null, district: null })
  return file
}

/** 대화 초기화 때 첨부도 함께 정리한다. */
export function clearAttachment() {
  if (hasData()) clear()
}

// ── 분석 결과(화면 보관용) ────────────────────────────────
/** 화면에 보관하는 결과. 응답 원본 대신 표시에 필요한 값만, 번호 형식은 가려서 둔다. */
export type ImageReply = {
  /** 피드백(FR-019)에만 쓰는 답변 ID */
  messageId: string
  imageType: ImageChatResponse['imageType']
  noEvidence: boolean
  isMock: boolean
  answer: string | null
  notice: NoticeSummary | null
  /** 배출 물품 안내(FR-014). 조회하지 못했거나 구·군이 필요하면 null */
  waste: WasteGuide | null
  /** 구·군을 고르면 배출 정보를 안내할 수 있는 상태(UC-004 E3) */
  needsDistrict: boolean
  sources: Source[]
  /** 'local': 외부 전송 없이 서버의 로컬 글자 인식(OCR)만으로 읽은 결과(팀 합의 전 확장) */
  analysisMode?: 'local' | 'vlm'
}

export function toImageReply(response: ImageChatResponse): ImageReply {
  const mask = (text: string) => maskChatText(text)
  const maybe = (text: string | null | undefined) => (text == null ? null : mask(text))
  return {
    messageId: response.messageId,
    imageType: response.imageType,
    noEvidence: response.noEvidence,
    isMock: response.isMock === true,
    ...(response.analysisMode === 'local' || response.analysisMode === 'vlm' ? { analysisMode: response.analysisMode } : {}),
    answer: response.answer === null ? null : mask(response.answer),
    notice: response.notice && {
      title: mask(response.notice.title),
      summary: mask(response.notice.summary),
      deadline: response.notice.deadline === null ? null : mask(response.notice.deadline),
      items: response.notice.items.map(mask),
    },
    waste: response.waste ? {
      itemName: mask(response.waste.itemName),
      district: response.waste.district,
      method: maybe(response.waste.method),
      days: response.waste.days.map(mask),
      time: maybe(response.waste.time),
      // 확장 항목(팀 합의 전). 표시에 쓰는 값만 가려서 둔다(담당 부서 전화번호 등은 두지 않는다).
      ...(response.waste.status ? {
        status: response.waste.status,
        category: response.waste.category,
        categoryLabel: maybe(response.waste.categoryLabel) ?? undefined,
        place: maybe(response.waste.place),
        exceptions: maybe(response.waste.exceptions),
        baseDate: response.waste.baseDate ?? null,
        reason: maybe(response.waste.reason) ?? undefined,
        zones: (response.waste.zones ?? []).map((zone) => ({
          managementArea: maybe(zone.managementArea), targetArea: maybe(zone.targetArea), method: maybe(zone.method),
          daysRaw: maybe(zone.daysRaw), days: zone.days.map(mask), time: maybe(zone.time), timeRaw: maybe(zone.timeRaw),
          place: maybe(zone.place), uncollectedDays: maybe(zone.uncollectedDays), baseDate: zone.baseDate,
        })),
      } : {}),
    } : null,
    needsDistrict: 'needsDistrict' in response && response.needsDistrict === true,
    sources: response.sources.map((source) => ({ ...source, title: mask(source.title), provider: mask(source.provider) })),
  }
}
