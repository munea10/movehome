// 생활 조건 임시 저장소(FR-006, NFR-003).
// - 입력 중인 값과 저장한 조건을 메모리에만 둔다. URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 화면을 이동해도 유지되고, 상담과 같은 미사용 30분 정책(lib/session.ts)으로 지운다.
// - "상담의 새 대화"는 대화만 지운다. 조건은 여기의 resetConditions 또는 세션 만료로만 지운다.
import type { LivingConditions } from '@/api/types'
import {
  EMPTY_DRAFT, evaluateConditions, isEmptyDraft,
  type ConditionErrors, type ConditionsDraft,
} from './conditions'
import { checkSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

type ConditionsNotice = SessionExpiry | 'reset' | null
type ConditionsState = {
  draft: ConditionsDraft
  /** 검증을 통과해 저장한 조건. 이후 기능(추천·혜택)에 전달할 수 있는 값 */
  saved: LivingConditions | null
  /** 저장 당시 입력의 키. 현재 입력과 같으면 변경 사항이 없는 것 */
  savedKey: string
  notice: ConditionsNotice
  revision: number
}

let state: ConditionsState = { draft: EMPTY_DRAFT, saved: null, savedKey: '', notice: null, revision: 0 }
const listeners = new Set<() => void>()

export const getConditionsState = () => state
export function subscribeConditions(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: ConditionsState) {
  state = next
  listeners.forEach((listener) => listener())
}

const hasData = () => state.saved !== null || !isEmptyDraft(state.draft)

function clear(notice: ConditionsNotice) {
  setState({ draft: EMPTY_DRAFT, saved: null, savedKey: '', notice, revision: state.revision + 1 })
}

const unregister = registerSessionPart({ hasData, expire: clear })
import.meta.hot?.dispose(unregister)

export function updateDraft(patch: Partial<ConditionsDraft>) {
  if (checkSession()) return
  setState({
    ...state,
    draft: { ...state.draft, ...patch },
    notice: state.notice === 'reset' ? null : state.notice,
  })
  touchSession()
}

export function toggleFacility(code: string) {
  checkSession()
  const { facilities } = state.draft
  updateDraft({ facilities: facilities.includes(code) ? facilities.filter((f) => f !== code) : [...facilities, code] })
}

type SaveResult = { ok: true; changed: boolean } | { ok: false; errors: ConditionErrors }

/** 검증을 통과한 조건만 저장한다. 이미 같은 내용으로 저장돼 있으면 다시 저장하지 않는다. */
export function saveConditions(): SaveResult {
  checkSession()
  const result = evaluateConditions(state.draft)
  if (!result.ok) return result
  const saved = result.conditions
  const key = JSON.stringify(saved)
  if (state.saved && state.savedKey === key) return { ok: true, changed: false }
  setState({ ...state, saved, savedKey: key, notice: null })
  touchSession()
  return { ok: true, changed: true }
}

/** 입력과 저장된 조건을 모두 지운다(상담 대화는 지우지 않는다). */
export function resetConditions() {
  if (checkSession()) return
  clear('reset')
  touchSession()
}
