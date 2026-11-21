// 동네 추천 상태(FR-007, NFR-003).
// - 저장된 생활 조건(conditions-store의 saved)만 읽는다. 저장하지 않은 입력 초안은 사용하지 않고 조건을 바꾸지도 않는다.
// - 요청 조건은 POST 본문으로만 보낸다. 조건·결과·비교 선택은 메모리에만 두고 URL·저장소·Query 캐시·콘솔에 남기지 않는다.
// - 조건 초기화·30분 미사용·SESSION_EXPIRED 때 지운다. 저장 조건이 다른 값으로 바뀌면 이전 결과를 '이전 조건의 결과'로 구분한다.
// - 동네 비교(FR-009): 비교 선택과 비교 결과도 같은 저장소에 두어 추천 결과와 함께 지운다. 비교 요청에는 동네 ID만 쓴다.
//   추천을 다시 받으면 이전 추천의 비교 선택·결과를 버려, 다른 추천 결과의 동네가 섞여 비교되지 않게 한다.
import { compareNeighborhoods, isValidCompareIds, recommendNeighborhoods } from '@/api/neighborhoods'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { CompareResponse, RecommendResponse } from '@/api/types'
import { summarize } from './conditions'
import { getConditionsState, subscribeConditions } from './conditions-store'
import { checkSession, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

export const MAX_COMPARE = 3 // FR-009: 2~3곳 비교
export const MIN_COMPARE = 2
export type NeighborhoodNotice = SessionExpiry | 'conditions-reset' | null
type Status = 'idle' | 'loading' | 'success' | 'error'
/** 결과는 요청에 쓴 조건의 키·요약과 함께 보관해, 이후 조건이 바뀌어도 구분할 수 있다. */
type Result = { conditionsKey: string; labels: string[]; response: RecommendResponse }

/** 비교 결과는 요청한 동네 ID 순서와 함께 보관해, 이후 선택이 바뀌어도 어떤 동네의 결과인지 알 수 있다. */
type CompareState = {
  status: Status
  ids: readonly string[]
  response: CompareResponse | null
  error: ApiError | null
}

type NeighborhoodState = {
  status: Status
  result: Result | null
  error: ApiError | null
  notice: NeighborhoodNotice
  /** 동네 비교(FR-009)용 선택 */
  compareIds: readonly string[]
  compare: CompareState
  revision: number
}

const NO_COMPARE: CompareState = { status: 'idle', ids: [], response: null, error: null }
const initial = (notice: NeighborhoodNotice, revision: number): NeighborhoodState =>
  ({ status: 'idle', result: null, error: null, notice, compareIds: [], compare: NO_COMPARE, revision })

let state = initial(null, 0)
let inflight: AbortController | null = null
let compareInflight: AbortController | null = null
const listeners = new Set<() => void>()

export const getNeighborhoodState = () => state
export function subscribeNeighborhoods(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: NeighborhoodState) {
  state = next
  listeners.forEach((listener) => listener())
}

function abortInflight() {
  const controller = inflight
  inflight = null
  controller?.abort()
}

function abortCompare() {
  const controller = compareInflight
  compareInflight = null
  controller?.abort()
}

const hasData = () => state.status !== 'idle' || state.result !== null

function clear(notice: NeighborhoodNotice) {
  abortInflight()
  abortCompare()
  setState(initial(notice, state.revision + 1))
}

const unregister = registerSessionPart({ hasData, expire: clear })
import.meta.hot?.dispose(unregister)

/** 저장된 생활 조건의 비교용 키. 저장 조건이 없으면 빈 문자열. */
export const conditionsKey = () => {
  const saved = getConditionsState().saved
  return saved ? JSON.stringify(saved) : ''
}

// ── 저장된 생활 조건 연동 ─────────────────────────────────
let lastKey = conditionsKey()

function syncFromSaved() {
  const key = conditionsKey()
  if (key === lastKey) return
  lastKey = key
  if (key === '') {
    // 생활 조건 초기화·만료: 이전 조건으로 만든 결과를 조용히 재사용하지 않는다.
    const conditionsNotice = getConditionsState().notice
    if (hasData()) {
      clear(conditionsNotice === 'idle' || conditionsNotice === 'session-expired' ? conditionsNotice : 'conditions-reset')
    }
    return
  }
  // 다른 조건으로 다시 저장: 진행 중 요청은 취소하고 이전 결과는 '이전 조건의 결과'로 남긴다.
  if (inflight || state.status === 'error') {
    abortInflight()
    setState({ ...state, status: state.result ? 'success' : 'idle', error: null })
  }
}

const unsubscribeConditions = subscribeConditions(syncFromSaved)
import.meta.hot?.dispose(unsubscribeConditions)

// ── 비교 선택 ─────────────────────────────────────────────
export function toggleCompare(id: string) {
  if (checkSession() || !state.result?.response.neighborhoods.some((n) => n.id === id)) return
  const has = state.compareIds.includes(id)
  if (!has && state.compareIds.length >= MAX_COMPARE) return
  setState({ ...state, compareIds: has ? state.compareIds.filter((v) => v !== id) : [...state.compareIds, id] })
  touchSession()
}

export type CompareOutcome = { kind: 'started' } | { kind: 'busy' } | { kind: 'too-few' } | { kind: 'no-result' }

/** 선택한 동네 2~3곳의 비교를 요청한다(UC-003). 1곳 이하이면 요청하지 않고 안내만 한다(E1). */
export function requestCompare(): CompareOutcome {
  checkSession()
  const items = state.result?.response.neighborhoods
  if (!items) return { kind: 'no-result' }
  // 추천 결과에 있는 동네만, 추천 순서대로 비교한다.
  const ids = items.filter((n) => state.compareIds.includes(n.id)).map((n) => n.id)
  if (ids.length < MIN_COMPARE) return { kind: 'too-few' }
  if (!isValidCompareIds(ids)) return { kind: 'no-result' }
  if (compareInflight) return { kind: 'busy' }
  const controller = new AbortController()
  compareInflight = controller
  setState({ ...state, compare: { status: 'loading', ids, response: null, error: null } })
  touchSession()
  void runCompare(ids, controller)
  return { kind: 'started' }
}

async function runCompare(ids: readonly string[], controller: AbortController) {
  try {
    const response = await compareNeighborhoods(ids, { signal: controller.signal })
    // 취소됐거나 세션이 만료된 뒤에 도착한 응답은 버린다.
    if (compareInflight !== controller || checkSession()) return
    setState({ ...state, compare: { status: 'success', ids, response, error: null } })
  } catch (error) {
    if (compareInflight !== controller || checkSession()) return
    const failure = safeError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    setState({ ...state, compare: { status: 'error', ids, response: null, error: failure } })
  } finally {
    if (compareInflight === controller) compareInflight = null
  }
}

// ── 조회 ──────────────────────────────────────────────────
export type RecommendOutcome = { kind: 'started' } | { kind: 'busy' } | { kind: 'no-conditions' }

export function requestRecommendation(): RecommendOutcome {
  checkSession()
  const saved = getConditionsState().saved
  if (!saved) return { kind: 'no-conditions' }
  if (inflight) return { kind: 'busy' }
  const controller = new AbortController()
  inflight = controller
  const key = conditionsKey()
  abortCompare()
  setState({ ...state, status: 'loading', result: null, error: null, notice: null, compareIds: [], compare: NO_COMPARE })
  touchSession()
  void run(saved, key, summarize(saved), controller)
  return { kind: 'started' }
}

/** 서버 메시지는 입력값을 되풀이할 수 있어 화면에는 코드별 고정 문구만 보여 준다. */
function safeError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

async function run(saved: NonNullable<ReturnType<typeof getConditionsState>['saved']>, key: string, labels: string[], controller: AbortController) {
  try {
    const response = await recommendNeighborhoods(saved, { signal: controller.signal })
    // 취소됐거나 세션이 만료된 뒤에 도착한 응답은 버린다.
    if (inflight !== controller || checkSession()) return
    setState({ ...state, status: 'success', result: { conditionsKey: key, labels, response }, error: null })
  } catch (error) {
    if (inflight !== controller || checkSession()) return
    const failure = safeError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    setState({ ...state, status: 'error', result: null, error: failure })
  } finally {
    if (inflight === controller) inflight = null
  }
}
