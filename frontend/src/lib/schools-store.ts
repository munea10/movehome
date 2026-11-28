// 학교 정보 조회 상태(FR-015·016, NFR-003).
// - 입력한 동네·주소는 개인정보일 수 있어 메모리에만 둔다. URL·localStorage·sessionStorage·콘솔·TanStack Query 키에 남기지 않고
//   요청도 POST 본문으로만 보낸다.
// - 상담·생활 조건과 같은 30분 미사용 정책(lib/session.ts)으로 입력·결과를 지운다.
// - 반경은 2km로 조회하고, 결과가 없으면 사용자가 확인한 뒤에만 5km로 넓힌다(UC-005 E2).
// - 학교 순위·배정은 다루지 않는다. 서버(현재는 Mock)가 준 목록과 기본정보만 보여 준다.
import { SCHOOL_QUERY_MAX, SCHOOL_RADIUS_M, safeSchoolError, searchSchools } from '@/api/schools'
import type { ApiError } from '@/api/errors'
import type { SchoolRadius, SchoolSearchResponse } from '@/api/types'
import { checkSession, createLineage, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

export type SchoolNotice = SessionExpiry | null
type Status = 'idle' | 'loading' | 'success' | 'error'
/** 결과는 조회에 쓴 검색어·반경과 함께 보관한다. 이후 입력칸을 고쳐도 어떤 조건의 결과인지 알 수 있다. */
type Result = { query: string; radiusM: SchoolRadius; response: SchoolSearchResponse }
type Request = { query: string; radiusM: SchoolRadius }

type SchoolState = {
  /** 입력칸의 현재 값(조회 전 초안 포함) */
  draft: string
  status: Status
  result: Result | null
  /** 마지막으로 요청한 조건. 오류 뒤 수동 재시도에 쓴다. */
  request: Request | null
  error: ApiError | null
  notice: SchoolNotice
  revision: number
}

const initial = (notice: SchoolNotice, revision: number): SchoolState =>
  ({ draft: '', status: 'idle', result: null, request: null, error: null, notice, revision })

let state = initial(null, 0)
let inflight: AbortController | null = null
const listeners = new Set<() => void>()

export const getSchoolState = () => state
export function subscribeSchools(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

const lineage = createLineage()
function setState(next: SchoolState) {
  state = next
  lineage.note({ draft: state.draft })
  listeners.forEach((listener) => listener())
}

function abortInflight() {
  const controller = inflight
  inflight = null
  controller?.abort()
}

const hasData = () => state.status !== 'idle' || state.result !== null || state.draft !== ''

/** 세션 만료·초기화: 입력, 요청 상태, 결과를 모두 지우고 진행 중인 요청을 취소한다. */
function clear(notice: SchoolNotice) {
  abortInflight()
  setState(initial(notice, state.revision + 1))
}

const unregister = registerSessionPart({
  hasData,
  expire: clear,
  capture: () => (lineage.start({ draft: state.draft }), { draft: state.draft, revision: state.revision }),
  expireCaptured: () => {
    // 그때 있던 결과·요청과 그때 초안을 고친 입력은 지우고, 새로 쓴 독립 초안은 남긴다(C7).
    const keep = lineage.carries({ draft: state.draft }) ? '' : state.draft // 비운 적 없이 이어 고친 초안은 지운다
    clear('session-expired')
    if (keep) setState({ ...state, draft: keep })
  },
})
import.meta.hot?.dispose(unregister)

/** 입력 검증. 통과하면 앞뒤 공백을 뺀 검색어, 아니면 안내 문구. */
export function validateSchoolQuery(text: string): { ok: true; query: string } | { ok: false; message: string } {
  const query = text.trim().replace(/\s+/g, ' ')
  if (!query) return { ok: false, message: '동네 이름이나 주소를 입력해 주세요.' }
  if (query.length > SCHOOL_QUERY_MAX) return { ok: false, message: `${SCHOOL_QUERY_MAX}자 이하로 입력해 주세요.` }
  // 줄바꿈·탭 등 제어 문자는 받지 않는다.
  if ([...query].some((character) => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127)) {
    return { ok: false, message: '입력할 수 없는 문자가 있어요.' }
  }
  return { ok: true, query }
}

export function setSchoolDraft(text: string) {
  if (checkSession()) return
  setState({ ...state, draft: text })
  touchSession()
}

/** 입력과 결과를 모두 비운다. */
export function resetSchools() {
  if (checkSession()) return
  clear(null)
  touchSession()
}

export type SearchOutcome = { kind: 'started' } | { kind: 'busy' } | { kind: 'invalid'; message: string }

function start(request: Request): SearchOutcome {
  const controller = new AbortController()
  inflight = controller
  setState({ ...state, status: 'loading', result: null, request, error: null, notice: null })
  touchSession()
  void run(request, controller)
  return { kind: 'started' }
}

/** 입력칸의 동네·주소로 반경 2km 학교를 조회한다. */
export function submitSchoolSearch(): SearchOutcome {
  checkSession()
  if (inflight) return { kind: 'busy' }
  const checked = validateSchoolQuery(state.draft)
  if (!checked.ok) return { kind: 'invalid', message: checked.message }
  return start({ query: checked.query, radiusM: SCHOOL_RADIUS_M.default })
}

/** 반경 2km에 학교가 없을 때 사용자가 확인하면, 같은 검색어로 5km까지 넓혀 조회한다. */
export function expandSchoolSearch(): SearchOutcome {
  checkSession()
  if (inflight) return { kind: 'busy' }
  const last = state.result
  if (!last || last.radiusM !== SCHOOL_RADIUS_M.default || !last.response.locationFound || last.response.schools.length > 0) {
    return { kind: 'invalid', message: '반경을 넓힐 수 있는 조회 결과가 없어요.' }
  }
  return start({ query: last.query, radiusM: SCHOOL_RADIUS_M.expanded })
}

/** 오류 뒤 같은 조건(검색어·반경)으로 다시 조회한다. 자동으로 재시도하지 않는다. */
export function retrySchoolSearch(): SearchOutcome {
  checkSession()
  if (inflight) return { kind: 'busy' }
  if (!state.request || state.status !== 'error') return { kind: 'invalid', message: '다시 시도할 조회가 없어요.' }
  return start(state.request)
}

async function run(request: Request, controller: AbortController) {
  try {
    const response = await searchSchools(request.query, request.radiusM, { signal: controller.signal })
    // 취소됐거나 세션이 만료된 뒤에 도착한 응답은 버린다.
    if (inflight !== controller || checkSession()) return
    setState({ ...state, status: 'success', result: { ...request, response }, error: null })
  } catch (error) {
    if (inflight !== controller || checkSession()) return
    const failure = safeSchoolError(error)
    if (failure.code === 'SESSION_EXPIRED') {
      expireSession('session-expired')
      return
    }
    setState({ ...state, status: 'error', result: null, error: failure })
  } finally {
    if (inflight === controller) inflight = null
  }
}
