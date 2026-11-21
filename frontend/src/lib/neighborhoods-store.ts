// 동네 추천 상태(FR-007, NFR-003).
// - 저장된 생활 조건(conditions-store의 saved)만 읽는다. 저장하지 않은 입력 초안은 사용하지 않고 조건을 바꾸지도 않는다.
// - 요청 조건은 POST 본문으로만 보낸다. 조건·결과·비교 선택은 메모리에만 두고 URL·저장소·Query 캐시·콘솔에 남기지 않는다.
// - 조건 초기화·30분 미사용·SESSION_EXPIRED 때 지운다. 저장 조건이 다른 값으로 바뀌면 이전 결과를 '이전 조건의 결과'로 구분한다.
import { recommendNeighborhoods } from '@/api/neighborhoods'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { RecommendResponse } from '@/api/types'
import { summarize } from './conditions'
import { getConditionsState, subscribeConditions } from './conditions-store'
import { checkSession, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

export const MAX_COMPARE = 3 // FR-009: 2~3곳 비교
export type NeighborhoodNotice = SessionExpiry | 'conditions-reset' | null
type Status = 'idle' | 'loading' | 'success' | 'error'
/** 결과는 요청에 쓴 조건의 키·요약과 함께 보관해, 이후 조건이 바뀌어도 구분할 수 있다. */
type Result = { conditionsKey: string; labels: string[]; response: RecommendResponse }

type NeighborhoodState = {
  status: Status
  result: Result | null
  error: ApiError | null
  notice: NeighborhoodNotice
  /** 동네 비교(FR-009) 연결용 선택. 비교 화면은 후속 구현 */
  compareIds: readonly string[]
  revision: number
}

const initial = (notice: NeighborhoodNotice, revision: number): NeighborhoodState =>
  ({ status: 'idle', result: null, error: null, notice, compareIds: [], revision })

let state = initial(null, 0)
let inflight: AbortController | null = null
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

const hasData = () => state.status !== 'idle' || state.result !== null

function clear(notice: NeighborhoodNotice) {
  abortInflight()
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
  setState({ ...state, status: 'loading', result: null, error: null, notice: null, compareIds: [] })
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
