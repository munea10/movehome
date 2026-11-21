// 지원 혜택 조회 상태(FR-010, NFR-003).
// - 조회 조건·결과를 메모리에만 둔다. URL·localStorage·sessionStorage·콘솔·TanStack Query 키에 남기지 않는다.
// - 저장된 생활 조건(conditions-store의 saved)은 읽기만 한다. 여기서 바꾼 값은 생활 조건에 쓰지 않는다.
//   저장하지 않은 생활 조건 입력 초안(draft)은 사용하지 않는다.
// - 사용자가 직접 바꾼 항목(touched)은 생활 조건이 바뀌어도 덮어쓰지 않는다. 바꾸지 않은 항목만 저장값을 따라간다.
// - 상담·생활 조건과 같은 30분 미사용 정책(lib/session.ts)으로 지운다.
import { BENEFIT_DETAIL_KEY, getBenefits, safeBenefitError } from '@/api/benefits'
import type { ApiError } from '@/api/errors'
import type { BenefitListResponse } from '@/api/types'
import { getConditionsState, subscribeConditions } from './conditions-store'
import { AGE_OPTIONS, DISTRICTS, HOUSEHOLD_OPTIONS } from './conditions'
import { queryClient } from './query-client'
import { checkSession, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

export const FILTER_KEYS = ['district', 'ageGroup', 'householdType'] as const
export type FilterKey = (typeof FILTER_KEYS)[number]
export type BenefitFilter = Record<FilterKey, string>

export type BenefitNotice = SessionExpiry | 'conditions-reset' | 'conditions-changed' | null
type Status = 'idle' | 'loading' | 'success' | 'error'
/** 결과는 조회에 사용한 조건과 함께 보관한다. 이후 조건이 바뀌어도 어떤 조건의 결과인지 알 수 있다. */
type Result = { query: BenefitFilter; response: BenefitListResponse }

type BenefitState = {
  filter: BenefitFilter
  /** 사용자가 직접 고른 항목. 이 항목은 저장된 생활 조건을 따라가지 않는다. */
  touched: Record<FilterKey, boolean>
  status: Status
  result: Result | null
  error: ApiError | null
  notice: BenefitNotice
  revision: number
}

const EMPTY_FILTER: BenefitFilter = { district: '', ageGroup: '', householdType: '' }
const UNTOUCHED: BenefitState['touched'] = { district: false, ageGroup: false, householdType: false }
const initial = (notice: BenefitNotice, revision: number): BenefitState =>
  ({ filter: EMPTY_FILTER, touched: UNTOUCHED, status: 'idle', result: null, error: null, notice, revision })

let state = initial(null, 0)
let inflight: AbortController | null = null
const listeners = new Set<() => void>()

export const getBenefitState = () => state
export function subscribeBenefits(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: BenefitState) {
  state = next
  listeners.forEach((listener) => listener())
}

function abortInflight() {
  const controller = inflight
  inflight = null
  controller?.abort()
}

const hasData = () =>
  state.status !== 'idle' || state.result !== null || FILTER_KEYS.some((key) => state.filter[key] !== '') ||
  queryClient.getQueryCache().findAll({ queryKey: [BENEFIT_DETAIL_KEY] })
    .some(({ state }) => state.fetchStatus !== 'idle' || state.status !== 'pending')

/** 세션 만료·초기화: 조건, 요청 상태, 결과, 상세 조회 캐시를 모두 지운다. */
function clear(notice: BenefitNotice) {
  abortInflight()
  void queryClient.cancelQueries({ queryKey: [BENEFIT_DETAIL_KEY] })
  queryClient.removeQueries({ queryKey: [BENEFIT_DETAIL_KEY] })
  setState(initial(notice, state.revision + 1))
}

const unregister = registerSessionPart({ hasData, expire: clear })
import.meta.hot?.dispose(unregister)

// ── 저장된 생활 조건 연동 ─────────────────────────────────
let lastSaved = getConditionsState().saved

/** 저장된 생활 조건이 바뀌면, 직접 바꾸지 않은 항목만 따라가고 그 값으로 만든 이전 결과는 버린다. */
function syncFromSaved() {
  const { saved, notice: conditionsNotice } = getConditionsState()
  if (saved === lastSaved) return
  lastSaved = saved
  const filter = { ...state.filter }
  let changed = false
  for (const key of FILTER_KEYS) {
    if (state.touched[key]) continue
    const value = saved?.[key] ?? ''
    if (value !== filter[key]) {
      filter[key] = value
      changed = true
    }
  }
  if (!changed) return
  const hadResult = state.result !== null || state.status !== 'idle'
  abortInflight()
  let notice = state.notice
  if (!saved) {
    notice = conditionsNotice === 'idle' || conditionsNotice === 'session-expired' ? conditionsNotice : 'conditions-reset'
  } else if (hadResult) {
    notice = 'conditions-changed'
  }
  setState({ ...state, filter, status: 'idle', result: null, error: null, notice })
}

const unsubscribeConditions = subscribeConditions(syncFromSaved)
import.meta.hot?.dispose(unsubscribeConditions)

/** 저장된 생활 조건 중 혜택 조회에 쓰는 값. 없으면 빈 문자열. */
export function savedFilter(): BenefitFilter {
  const saved = getConditionsState().saved
  return { district: saved?.district ?? '', ageGroup: saved?.ageGroup ?? '', householdType: saved?.householdType ?? '' }
}

// ── 조건 편집 ─────────────────────────────────────────────
/** 조건이 바뀌면 진행 중인 요청을 취소한다. 이전 결과는 '이전 조건의 결과'로 남기고 새 조회를 안내한다. */
function applyFilter(filter: BenefitFilter, touched: BenefitState['touched'], notice: BenefitNotice = null) {
  abortInflight()
  setState({ ...state, filter, touched, status: state.status === 'success' ? 'success' : 'idle', error: null, notice })
}

export function updateFilter(patch: Partial<BenefitFilter>) {
  if (checkSession()) return
  const touched = { ...state.touched }
  for (const key of FILTER_KEYS) if (key in patch) touched[key] = true
  applyFilter({ ...state.filter, ...patch }, touched)
  touchSession()
}

/** 저장된 생활 조건의 값을 다시 불러온다. 저장값이 없는 항목은 그대로 둔다. */
export function loadSavedFilter() {
  if (checkSession()) return
  const saved = savedFilter()
  const filter = { ...state.filter }
  const touched = { ...state.touched }
  for (const key of FILTER_KEYS) {
    if (!saved[key]) continue
    filter[key] = saved[key]
    touched[key] = false
  }
  applyFilter(filter, touched)
  touchSession()
}

/** 조건과 결과를 모두 비운다. 비운 항목은 저장된 생활 조건이 있어도 다시 채우지 않는다. */
export function resetFilter() {
  if (checkSession()) return
  abortInflight()
  setState({ ...initial(null, state.revision + 1), touched: { district: true, ageGroup: true, householdType: true } })
  touchSession()
}

const allowedFilters: Record<FilterKey, readonly string[]> = {
  district: DISTRICTS,
  ageGroup: AGE_OPTIONS.map(({ code }) => code),
  householdType: HOUSEHOLD_OPTIONS.map(({ code }) => code),
}
export const missingFields = (filter: BenefitFilter) =>
  FILTER_KEYS.filter((key) => !allowedFilters[key].includes(filter[key]))

// ── 조회 ──────────────────────────────────────────────────
export type SearchOutcome = { kind: 'started' } | { kind: 'busy' } | { kind: 'missing'; missing: FilterKey[] }

export function searchBenefits(): SearchOutcome {
  checkSession()
  if (inflight) return { kind: 'busy' }
  const missing = missingFields(state.filter)
  if (missing.length > 0) return { kind: 'missing', missing }
  const query = { ...state.filter }
  const controller = new AbortController()
  inflight = controller
  setState({ ...state, status: 'loading', result: null, error: null, notice: null })
  touchSession()
  void run(query, controller)
  return { kind: 'started' }
}

async function run(query: BenefitFilter, controller: AbortController) {
  try {
    const response = await getBenefits(query, { signal: controller.signal })
    // 취소됐거나 세션이 만료된 뒤에 도착한 응답은 버린다.
    if (inflight !== controller || checkSession()) return
    setState({ ...state, status: 'success', result: { query, response }, error: null })
  } catch (error) {
    if (inflight !== controller || checkSession()) return
    const failure = safeBenefitError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    setState({ ...state, status: 'error', result: null, error: failure })
  } finally {
    if (inflight === controller) inflight = null
  }
}
