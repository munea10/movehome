// 관리자 데이터 관리 상태(FR-018, NFR-007).
// - 비밀번호와 토큰은 이 저장소에도 두지 않는다. 로그인 폼이 값을 한 번 전달하고 지운다. 인증 세션은 서버가 관리한다.
// - 서버가 인증을 확인해 준 응답(authenticated: true)일 때만 로그인 상태가 된다. 접근 거부(401·403)는 로그인·접근 거부 화면으로 돌린다.
// - 로그인 상태와 갱신 기록은 메모리에만 두고 URL·localStorage·sessionStorage·콘솔에 남기지 않는다. 공통 세션(30분 미사용)에 등록되어 만료되면 지운다.
// - 갱신 작업은 한 번에 하나만 실행한다(중복 실행 방지). 진행 상태는 서버 작업을 조회해 표시하며 자동 재요청(POST)은 하지 않는다.
// - CSRF 토큰은 로그인 응답에서 받아 이 모듈 변수(메모리)에만 두고, 상태 변경 요청 머리글로만 보낸다. 화면 상태·저장소에 넣지 않는다.
// - 로그아웃·30분 미사용 만료 때 서버 로그아웃 API를 불러 서버 세션도 폐기한다(실패해도 화면 상태는 지운다).
import { adminLogin, adminLogout, getAdminDatasets, getAdminFeedback, getAdminJob, startAdminJob, isAdminDataset } from '@/api/admin'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { AdminDatasetId, AdminDatasetsResponse, AdminFeedbackSummary, AdminJob } from '@/api/types'
import { checkSession, expireSession, registerSessionPart, touchSession, type SessionExpiry } from './session'

export const POLL_INTERVAL_MS = 2000
export const POLL_MAX_FAILURES = 3
export const POLL_MAX_MS = 10 * 60 * 1000
export const MAX_HISTORY = 20

export type AdminAuth = 'signed-out' | 'signing-in' | 'signed-in' | 'denied'
export type AdminNotice = SessionExpiry | 'unauthorized' | null
/** idle: 실행 가능 / starting: 시작 요청 중 / running: 서버 작업 진행 중 / stalled: 상태를 확인하지 못해 사용자가 다시 확인해야 함 */
export type AdminPhase = 'idle' | 'starting' | 'running' | 'stalled'

type AdminState = {
  auth: AdminAuth
  loginError: ApiError | null
  notice: AdminNotice
  dataset: AdminDatasetId | null
  phase: AdminPhase
  /** 진행 중인 작업의 가장 최근 상태 */
  current: AdminJob | null
  /** 시작 실패·상태 확인 실패 */
  runError: ApiError | null
  /** 이 화면에서 끝난 작업(최신순). 서버의 수집 이력은 overview의 lastJob을 본다. */
  history: readonly AdminJob[]
  /** 서버의 데이터 종류별 수집 상태 */
  overview: AdminDatasetsResponse | null
  overviewError: ApiError | null
  feedback: AdminFeedbackSummary | null
  revision: number
}

const initial = (revision: number, notice: AdminNotice = null): AdminState => ({
  auth: 'signed-out', loginError: null, notice, dataset: null, phase: 'idle', current: null, runError: null, history: [],
  overview: null, overviewError: null, feedback: null, revision,
})

let state = initial(0)
let controller: AbortController | null = null
let pollTimer: ReturnType<typeof setTimeout> | undefined
let startedAt = 0
let failures = 0
/** CSRF 토큰(메모리 전용) */
let csrfToken: string | null = null
const listeners = new Set<() => void>()

export const getAdminState = () => state
export function subscribeAdmin(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setState(next: AdminState) {
  state = next
  listeners.forEach((listener) => listener())
}

function stopWork() {
  controller?.abort()
  controller = null
  clearTimeout(pollTimer)
  pollTimer = undefined
}

function reset(notice: AdminNotice = null) {
  stopWork()
  csrfToken = null
  setState(initial(state.revision + 1, notice))
}

/** 서버 세션을 폐기하고(가능하면) 화면 상태를 지운다. */
function signOutEverywhere(notice: AdminNotice = null) {
  const token = csrfToken
  const wasSignedIn = state.auth === 'signed-in'
  reset(notice)
  if (wasSignedIn) void adminLogout(token).catch(() => undefined)
}

const hasData = () => state.auth !== 'signed-out' || state.history.length > 0 || state.current !== null
const unregister = registerSessionPart({ hasData, expire: (reason) => signOutEverywhere(reason) })
import.meta.hot?.dispose(unregister)

/** 화면을 열 때 30분이 지났는지 확인한다. */
export function checkAdminIdle() {
  checkSession()
}

function safeError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  const blocked = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE', 'CONFLICT', 'UNAUTHORIZED', 'FORBIDDEN']
  const retryable = error instanceof ApiError && error.retryable && !blocked.includes(code)
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), retryable)
}

/** 인증이 풀렸거나 거부된 응답이면 화면을 전환하고 true. */
function handleAuthFailure(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false
  if (error.code === 'SESSION_EXPIRED') {
    expireSession('session-expired')
    return true
  }
  if (error.status === 403 || error.code === 'FORBIDDEN') {
    stopWork()
    setState({ ...initial(state.revision + 1), auth: 'denied' })
    return true
  }
  if (error.status === 401 || error.code === 'UNAUTHORIZED') {
    reset('unauthorized')
    return true
  }
  return false
}

export function adminSignIn(username: string, password: string): boolean {
  if (checkSession() || state.auth === 'signing-in' || state.auth === 'signed-in') return false
  const token = new AbortController()
  controller = token
  setState({ ...state, auth: 'signing-in', loginError: null, notice: null })
  touchSession()
  void (async () => {
    try {
      const response = await adminLogin(username, password, { signal: token.signal })
      if (controller !== token) return
      csrfToken = response.csrfToken ?? null
      setState({ ...state, auth: 'signed-in', loginError: null })
      void refreshOverview()
    } catch (error) {
      if (controller !== token) return
      if (error instanceof ApiError && (error.status === 403 || error.code === 'FORBIDDEN')) {
        setState({ ...state, auth: 'denied' })
      } else {
        setState({ ...state, auth: 'signed-out', loginError: safeError(error) })
      }
    } finally {
      if (controller === token) controller = null
    }
  })()
  return true
}

/** 서버 세션을 폐기하고 화면의 로그인 상태와 갱신 기록을 지운다. */
export function adminSignOut() {
  if (checkSession()) return
  signOutEverywhere()
  touchSession()
}

/** 서버의 데이터 종류별 상태와 피드백 집계를 다시 읽는다. 실패해도 갱신 실행 화면은 유지한다. */
export async function refreshOverview() {
  if (state.auth !== 'signed-in') return
  const revision = state.revision
  try {
    const [overview, feedback] = await Promise.all([getAdminDatasets(), getAdminFeedback()])
    if (revision !== state.revision || state.auth !== 'signed-in') return
    setState({ ...state, overview, feedback, overviewError: null })
  } catch (error) {
    if (revision !== state.revision) return
    if (handleAuthFailure(error)) return
    setState({ ...state, overviewError: safeError(error) })
  }
}

/** 서버가 실행할 수 없다고 알린 데이터 종류(상태를 읽기 전에는 막지 않는다. 서버도 다시 확인한다). */
const blockedByServer = (dataset: AdminDatasetId) => state.overview?.items.find((item) => item.dataset === dataset)?.runnable === false

/** 접근 거부 화면에서 로그인 화면으로 돌아간다. */
export function leaveDenied() {
  if (state.auth === 'denied') reset()
}

export function selectDataset(dataset: AdminDatasetId) {
  if (checkSession() || state.auth !== 'signed-in' || state.phase !== 'idle' || !isAdminDataset(dataset) || blockedByServer(dataset)) return
  setState({ ...state, dataset, runError: null })
  touchSession()
}

function finish(job: AdminJob) {
  stopWork()
  setState({ ...state, phase: 'idle', current: null, runError: null, history: [job, ...state.history].slice(0, MAX_HISTORY) })
  void refreshOverview()
}

/** 선택한 데이터 종류의 갱신을 시작한다. 이미 실행 중이면 시작하지 않는다. */
export function runSelectedJob(): boolean {
  const dataset = state.dataset
  if (checkSession() || state.auth !== 'signed-in' || state.phase !== 'idle' || !dataset || blockedByServer(dataset)) return false
  const token = new AbortController()
  controller = token
  startedAt = Date.now()
  failures = 0
  setState({ ...state, phase: 'starting', current: null, runError: null })
  touchSession()
  void (async () => {
    try {
      const job = await startAdminJob(dataset, csrfToken, { signal: token.signal })
      if (controller !== token) return
      controller = null
      if (job.status === 'succeeded' || job.status === 'failed') finish(job)
      else {
        setState({ ...state, phase: 'running', current: job })
        schedulePoll(job)
      }
    } catch (error) {
      if (controller !== token) return
      controller = null
      if (handleAuthFailure(error)) return
      setState({ ...state, phase: 'idle', runError: safeError(error) })
    }
  })()
  return true
}

function schedulePoll(job: AdminJob) {
  clearTimeout(pollTimer)
  pollTimer = setTimeout(() => void poll(job), POLL_INTERVAL_MS)
}

async function poll(job: AdminJob) {
  const token = new AbortController()
  controller = token
  try {
    const next = await getAdminJob(job.jobId, job.dataset, { signal: token.signal })
    if (controller !== token) return
    controller = null
    failures = 0
    if (next.status === 'succeeded' || next.status === 'failed') {
      finish(next)
      return
    }
    setState({ ...state, current: next, runError: null })
    if (Date.now() - startedAt > POLL_MAX_MS) {
      // 너무 오래 끝나지 않으면 자동 확인을 멈추고 사용자가 직접 다시 확인하게 한다.
      setState({ ...state, phase: 'stalled', runError: new ApiError(0, 'CLIENT_TIMEOUT', fallbackMessage('CLIENT_TIMEOUT')) })
      return
    }
    schedulePoll(next)
  } catch (error) {
    if (controller !== token) return
    controller = null
    if (handleAuthFailure(error)) return
    failures += 1
    const failure = safeError(error)
    if (failures >= POLL_MAX_FAILURES || !failure.retryable) {
      setState({ ...state, phase: 'stalled', runError: failure })
    } else {
      schedulePoll(job)
    }
  }
}

/** 상태를 확인하지 못해 멈춘 작업을 사용자가 다시 확인한다(새 작업을 시작하지 않는다). */
export function recheckJob(): boolean {
  const job = state.current
  if (checkSession() || state.auth !== 'signed-in' || state.phase !== 'stalled' || !job) return false
  failures = 0
  startedAt = Date.now()
  setState({ ...state, phase: 'running', runError: null })
  touchSession()
  void poll(job)
  return true
}
