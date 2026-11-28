// 생활 조건 저장소(FR-006, UC-006, NFR-003).
// - 저장은 서버 세션(PUT /api/session/conditions, HttpOnly 쿠키)에 하고, 서버가 받은 뒤에만 '저장됨'으로 본다.
//   화면 메모리에는 입력 초안과 마지막으로 저장한 값만 둔다. URL·localStorage·sessionStorage·콘솔에 남기지 않는다.
// - 새로고침 뒤 처음 조건을 쓰는 화면에 들어가면 서버 세션에서 한 번 불러온다(UC-006 기본 흐름 1). 홈은 요청하지 않는다.
//   사용자가 이미 입력을 시작했거나 저장했으면 불러온 값으로 덮어쓰지 않는다.
// - 서버 요청(저장·삭제·세션 종료)은 순서대로 보내서, 초기화 뒤에 이전 저장이 늦게 반영되는 일이 없게 한다.
// - "상담의 새 대화"는 대화만 지운다. 조건은 resetConditions, 세션 만료, endSession(전체 종료)으로 지운다.
//   이 탭의 30분 미사용 만료는 이 탭의 값만 지운다. 서버 세션은 다른 탭이 쓰고 있을 수 있으므로 서버가 마지막 활동 시간으로 만료한다.
//   서버가 SESSION_EXPIRED를 주면 서버 데이터는 이미 지워진 것이다(공통 처리는 api/client.ts → session.ts).
import { ApiError } from '@/api/errors'
import { isMockEnabledFor } from '@/api/mock-config'
import {
  deleteSessionConditions, endServerSession, fetchSessionConditions, safeSessionError, saveSessionConditions,
} from '@/api/session'
import type { LivingConditions } from '@/api/types'
import {
  EMPTY_DRAFT, evaluateConditions, isEmptyDraft,
  type ConditionErrors, type ConditionsDraft,
} from './conditions'
import {
  announceConditions, announceSessionEnd, announceSessionEndFailed, announceSessionEnding, checkSession, createLineage, currentSession, expireSession, noteServerSession, registerConditionsListener,
  pendingStarts, registerPreviousClosedListener, registerSessionPart, releaseSession, scheduleSessionCheck, touchSession, withSessionLock, type ExpiryContext, type SessionExpiry,
} from './session'
import { ensureServerSession } from './session-start'

type ConditionsNotice = SessionExpiry | 'reset' | 'restored' | null
type RestoreStatus = 'idle' | 'loading' | 'done' | 'error'
type ConditionsState = {
  draft: ConditionsDraft
  /** 서버가 저장을 확인한 조건. 이후 기능(추천·혜택·배출 안내)이 읽는 값 */
  saved: LivingConditions | null
  /** 저장 당시 입력의 키. 현재 입력과 같으면 변경 사항이 없는 것 */
  savedKey: string
  notice: ConditionsNotice
  restore: RestoreStatus
  restoreError: ApiError | null
  saving: boolean
  saveError: ApiError | null
  /** 저장에 성공할 때마다 1 증가(화면의 초점 이동용) */
  saveCount: number
  /** 초기화했지만 서버 삭제를 확인하지 못함 */
  deleteFailed: boolean
  /** 세션 종료를 요청했지만 서버가 확인하지 못함(이 탭은 이미 비웠고, 다른 탭과 서버 데이터는 그대로다. 다시 시도할 수 있다) */
  endFailed: boolean
  revision: number
}

const initial = (notice: ConditionsNotice, revision: number, restore: RestoreStatus): ConditionsState => ({
  draft: EMPTY_DRAFT, saved: null, savedKey: '', notice, restore, restoreError: null,
  saving: false, saveError: null, saveCount: 0, deleteFailed: false, endFailed: false, revision,
})

let state = initial(null, 0, 'idle')
const listeners = new Set<() => void>()
/** 서버 세션에 이 탭이 저장한(또는 불러온) 조건이 남아 있을 수 있음 */
let serverMayHaveData = false
let restoreController: AbortController | null = null
let saveController: AbortController | null = null
let serverQueue: Promise<unknown> = Promise.resolve()

export const getConditionsState = () => state
export function subscribeConditions(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

const lineage = createLineage()
function setState(next: ConditionsState) {
  state = next
  lineage.note(state.draft)
  listeners.forEach((listener) => listener())
}

/** 서버 요청을 보낸 순서대로 처리한다. 앞 요청이 실패해도 다음 요청은 보낸다. */
function enqueue<T>(task: () => Promise<T>): Promise<T> {
  const run = serverQueue.then(task, task)
  serverQueue = run.catch(() => undefined)
  return run
}

const hasConditions = () => state.saved !== null || !isEmptyDraft(state.draft) || serverMayHaveData
/** 불러오는 중인 조건도 만료·종료 대상이다. 그러지 않으면 늦은 응답이 지운 조건을 되살린다. */
const hasData = () => hasConditions() || restoreController !== null

function clear(notice: ConditionsNotice) {
  restoreController?.abort()
  restoreController = null
  // 진행 중인 저장은 취소하지 않고 결과만 버린다. 뒤이은 삭제 요청이 저장 다음에 서버에 도착하도록 하기 위해서다.
  saveController = null
  setState(initial(notice, state.revision + 1, 'done'))
}

function expire(reason: SessionExpiry, { ended, replaced }: ExpiryContext) {
  if (reason === 'session-expired' && !ended && replaced && state.saving && saveController) {
    // 만료를 알게 된 지금 진행 중인 저장은 새 활동이다(B3). 이전 세션의 저장값만 지우고 저장은 새 세션으로 이어 간다.
    restoreController?.abort()
    restoreController = null
    serverMayHaveData = false
    setState({ ...state, saved: null, savedKey: '', notice: 'session-expired', restore: state.restore === 'loading' ? 'done' : state.restore })
    return
  }
  // 불러오는 중이기만 했다면 이 탭에는 지운 조건이 없다.
  const notice = reason === 'session-expired' || hasConditions() ? reason : null
  serverMayHaveData = false
  clear(notice)
  // Mock 세션은 이 탭의 메모리에만 있어 다른 탭과 공유되지 않는다. 탭 데이터이므로 함께 지운다.
  if (isMockEnabledFor('session')) void enqueue(() => endServerSession()).catch(() => undefined)
}

const part = {
  hasData,
  expire,
  capture: () => (lineage.start(state.draft), { draft: JSON.stringify(state.draft) }),
  expireCaptured: () => {
    // 저장값·불러온 값은 그때의 세션 것이므로 지운다. 초안은 종료 시작 때부터 비운 적 없이 이어진 칸이 하나라도 있으면 지우고,
    // 내용이 있는 칸이 모두 그 뒤 비웠다가 새로 쓴(또는 그때 비어 있던) 독립 입력이면 남긴다(C7, 변경 세대).
    const draft = lineage.carries(state.draft) ? null : state.draft
    expire('session-expired', { ended: true, sentSeq: Infinity })
    if (draft) setState({ ...state, draft })
  },
}
const unregister = registerSessionPart(part)
import.meta.hot?.dispose(unregister)

// B5: 같은 세션의 다른 탭이 저장·삭제하면 서버에서 다시 읽는다(탭 사이에는 값을 보내지 않는다).
// 사용자가 고치고 있는 초안(저장값과 다른 입력)은 덮어쓰지 않는다.
registerConditionsListener((cleared) => {
  if (state.saving) return
  const dirty = state.savedKey !== '' ? JSON.stringify(evaluateDraft()) !== state.savedKey : !isEmptyDraft(state.draft)
  if (cleared) {
    if (state.saved === null && !serverMayHaveData) return
    serverMayHaveData = false
    setState({ ...state, saved: null, savedKey: '', draft: dirty ? state.draft : EMPTY_DRAFT, notice: 'reset', revision: state.revision + 1 })
    return
  }
  const revision = state.revision
  void enqueue(async () => {
    if (state.revision !== revision || state.saving) return
    try {
      const conditions = parseRestored(await fetchSessionConditions())
      if (state.revision !== revision || state.saving || conditions === null) return
      serverMayHaveData = true
      const key = JSON.stringify(conditions)
      setState({ ...state, saved: conditions, savedKey: key, draft: dirty ? state.draft : draftFrom(conditions), restore: 'done' })
    } catch {
      // 다시 읽지 못하면 이 탭의 표시를 그대로 둔다(다음 요청에서 세션 상태를 다시 확인한다).
    }
  })
})

// 이 탭에 불러오기 전에 쿠키의 이전 세션이 끝났으면, 저장했던 조건이 지워졌음을 안내한다(보여 줄 값은 없다).
registerPreviousClosedListener(() => {
  if (state.saved === null && !state.saving && state.notice === null) setState({ ...state, notice: 'session-expired' })
})

function evaluateDraft(): LivingConditions | null {
  const result = evaluateConditions(state.draft)
  return result.ok ? result.conditions : null
}

// ── 서버 세션에서 불러오기 ─────────────────────────────────
function draftFrom(c: LivingConditions): ConditionsDraft {
  const monthly = c.housingType === 'monthly'
  return {
    workLocation: c.workLocation,
    householdType: c.householdType,
    housingType: monthly ? 'monthly' : 'jeonse',
    deposit: monthly && c.budget.depositMax !== null ? String(c.budget.depositMax) : '',
    monthlyRent: monthly && c.budget.monthlyRentMax !== null ? String(c.budget.monthlyRentMax) : '',
    jeonse: !monthly && c.budget.depositMax !== null ? String(c.budget.depositMax) : '',
    facilities: [...c.facilities],
    ageGroup: c.ageGroup ?? '',
    district: c.district ?? '',
  }
}

/** 키 순서와 무관하게 같은 값인지 비교한다. */
function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => sameValue(v, b[i]))
  }
  if (typeof a === 'object' && a !== null && typeof b === 'object' && b !== null) {
    const ka = Object.keys(a)
    const kb = Object.keys(b)
    return ka.length === kb.length && ka.every((k) => Object.hasOwn(b, k) && sameValue((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]))
  }
  return a === b
}

/** 서버가 준 값을 화면 규칙으로 다시 검증한다. 형식이 다르거나 정리 결과가 달라지면 쓰지 않는다. */
function parseRestored(value: unknown): LivingConditions | null {
  if (typeof value !== 'object' || value === null) return null
  const candidate = value as LivingConditions
  if (candidate.housingType !== 'monthly' && candidate.housingType !== 'jeonse') return null
  if (typeof candidate.budget !== 'object' || candidate.budget === null || !Array.isArray(candidate.facilities)) return null
  const evaluated = evaluateConditions(draftFrom(candidate))
  if (!evaluated.ok || !sameValue(evaluated.conditions, value)) return null
  return evaluated.conditions
}

/** 조건을 쓰는 화면(생활 조건·혜택·동네 추천·상담)에 들어왔을 때 호출한다. 페이지를 불러온 뒤 한 번만 자동 요청하고, 실패하면 화면의 다시 시도로만 재요청한다. */
export function ensureConditionsRestored() {
  checkSession()
  if (state.restore !== 'idle') return
  const controller = new AbortController()
  restoreController = controller
  const revision = state.revision
  setState({ ...state, restore: 'loading', restoreError: null })
  touchSession()
  // 만료·종료·초기화·저장이 먼저 일어났으면, 요청이 실제로 취소되지 않았더라도 늦은 응답을 버린다.
  const stale = () => restoreController !== controller || state.revision !== revision
  // 저장·삭제와 같은 순서로 보낸다.
  void enqueue(async () => {
    if (stale()) return
    try {
      const value = await fetchSessionConditions({ signal: controller.signal })
      if (stale() || checkSession()) return
      restoreController = null
      if (value !== null) noteServerSession()
      if (value === null) {
        setState({ ...state, restore: 'done' })
        return
      }
      const conditions = parseRestored(value)
      if (!conditions) {
        setState({ ...state, restore: 'error', restoreError: safeSessionError(new ApiError(200, 'INVALID_RESPONSE', '')) })
        return
      }
      serverMayHaveData = true
      if (state.saved !== null || state.saving) {
        // 불러오는 사이에 사용자가 저장했다면 그 값이 최신이다(곧 서버에 반영됨).
        setState({ ...state, restore: 'done' })
        return
      }
      const key = JSON.stringify(conditions)
      // 입력을 시작한 초안은 덮어쓰지 않는다. 비어 있을 때만 저장값으로 채운다.
      const draft = isEmptyDraft(state.draft) ? draftFrom(conditions) : state.draft
      setState({ ...state, saved: conditions, savedKey: key, draft, restore: 'done', notice: 'restored' })
      scheduleSessionCheck()
    } catch (error) {
      // SESSION_EXPIRED는 공통 만료 처리에서 이 저장소도 이미 지웠다(stale).
      if (stale() || checkSession()) return
      restoreController = null
      setState({ ...state, restore: 'error', restoreError: safeSessionError(error) })
    }
  })
}

export function retryRestore() {
  if (state.restore !== 'error') return
  touchSession()
  setState({ ...state, restore: 'idle', restoreError: null })
  ensureConditionsRestored()
}

// ── 입력 ─────────────────────────────────────────────────
export function updateDraft(patch: Partial<ConditionsDraft>) {
  if (checkSession()) return
  setState({
    ...state,
    draft: { ...state.draft, ...patch },
    notice: state.notice === 'reset' || state.notice === 'restored' ? null : state.notice,
    saveError: null,
  })
  touchSession()
}

export function toggleFacility(code: string) {
  checkSession()
  const { facilities } = state.draft
  updateDraft({ facilities: facilities.includes(code) ? facilities.filter((f) => f !== code) : [...facilities, code] })
}

// ── 저장 ─────────────────────────────────────────────────
type SaveResult = { ok: true; changed: boolean } | { ok: false; errors: ConditionErrors }

/**
 * 검증을 통과한 조건만 서버 세션에 저장한다. 이미 같은 내용으로 저장돼 있으면 다시 보내지 않는다.
 * changed: true면 저장 요청을 시작한 것이고, 결과는 상태(saving·saved·saveError)로 알린다.
 */
export function saveConditions(): SaveResult {
  checkSession()
  const result = evaluateConditions(state.draft)
  if (!result.ok) return result
  const conditions = result.conditions
  const key = JSON.stringify(conditions)
  if (state.saved && state.savedKey === key) return { ok: true, changed: false }
  if (state.saving) return { ok: true, changed: false }
  const controller = new AbortController()
  saveController = controller
  const revision = state.revision
  const stale = () => saveController !== controller || state.revision !== revision
  // 지금 저장하는 값이 최신이므로 불러오던 요청은 취소한다.
  const restoring = restoreController
  restoreController = null
  restoring?.abort()
  setState({ ...state, saving: true, saveError: null, notice: null, restore: restoring ? 'done' : state.restore })
  touchSession()
  void enqueue(async () => {
    // 앞 요청을 기다리는 사이 초기화·만료·종료됐으면 보내지 않는다.
    if (stale()) return
    try {
      // 새 세션 시작(브라우저 안에서 한 번에 하나)과 저장을 나눈다. 저장은 시작한 그 세션에만 한다(요청에 세션 식별자를 싣는다).
      await ensureServerSession(controller.signal, { always: true })
      if (stale() || checkSession()) return
      await saveSessionConditions(conditions, { signal: controller.signal })
      if (stale() || checkSession()) return
      saveController = null
      noteServerSession()
      serverMayHaveData = true
      setState({ ...state, saved: conditions, savedKey: key, saving: false, saveError: null, saveCount: state.saveCount + 1 })
      announceConditions(false)
    } catch (error) {
      // SESSION_EXPIRED는 공통 만료 처리에서 이 저장소도 이미 지웠다(stale).
      if (stale() || checkSession()) return
      saveController = null
      setState({ ...state, saving: false, saveError: safeSessionError(error), restore: restoring ? 'idle' : state.restore })
      // B7: 저장 때문에 취소한 불러오기가 있었으면, 저장이 실패한 지금 서버 값을 다시 불러온다(입력 중인 초안은 덮어쓰지 않음).
      if (restoring) ensureConditionsRestored()
    }
  })
  return { ok: true, changed: true }
}

// ── 초기화 ───────────────────────────────────────────────
function deleteOnServer(revision: number) {
  void enqueue(async () => {
    try {
      await deleteSessionConditions()
      serverMayHaveData = false
      if (state.revision === revision && state.deleteFailed) setState({ ...state, deleteFailed: false })
      announceConditions(true)
    } catch {
      if (state.revision === revision) setState({ ...state, deleteFailed: true })
    }
  })
}

/** 입력과 저장된 조건을 지우고 서버 세션의 조건도 삭제한다(상담 대화는 지우지 않는다). 화면에서는 즉시 지운다. */
export function resetConditions() {
  if (checkSession()) return
  clear('reset')
  touchSession()
  // 불러오는 중이었거나 저장 중이었을 수 있으므로 항상 서버 삭제를 요청한다(세션이 없으면 서버는 아무것도 하지 않음).
  deleteOnServer(state.revision)
}

/**
 * 서버 세션 전체를 명시적으로 종료한다(B6: 화면의 '내 정보 지우기'). 이 탭은 바로 비운다.
 * 같은 브라우저의 다른 탭은 서버가 종료를 확인한 뒤에만 비운다(C5: 실패한 종료가 다른 탭을 지우지 않음).
 * 서버가 확인하지 못하면 false이며 다시 시도할 수 있다(서버 데이터는 30분 미사용 뒤 스스로 지워진다).
 * 종료는 세션 시작과 같은 잠금 안에서 보내, 다른 탭이 그 사이 새 세션을 만들지 않게 한다(C2).
 */
export async function endSession(): Promise<boolean> {
  const ending = currentSession()
  let closed: string[] = []
  announceSessionEnding()
  expireSession('session-expired', { ended: true, unbind: false })
  try {
    // 앞선 저장이 늦어져도 종료는 바로 보낸다(종료한 세션의 저장은 서버가 거부). 종료 뒤의 새 저장은 종료가 끝난 다음에 보낸다.
    closed = await withSessionLock(() => {
      // 종료 전에 시작해 아직 끝나지 않은 다른 탭의 시작도 함께 무효화한다(C2 4차: 늦게 온 쿠키로 종료 전 초안을 저장하지 못하게).
      const request = endServerSession({ revoke: pendingStarts() })
      void enqueue(() => request).catch(() => undefined)
      return request
    })
  } catch {
    announceSessionEndFailed()
    setState({ ...state, endFailed: true })
    return false
  }
  const ended = [...new Set([...closed, ...(ending ? [ending] : [])])]
  ended.forEach(releaseSession)
  announceSessionEnd(ended)
  if (state.endFailed) setState({ ...state, endFailed: false })
  return true
}

export function retryServerDelete() {
  if (!state.deleteFailed) return
  touchSession()
  deleteOnServer(state.revision)
}
