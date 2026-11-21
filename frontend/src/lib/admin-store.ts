// 관리자 데이터 관리 상태(FR-018, NFR-007).
// - 비밀번호와 토큰은 이 저장소에도 두지 않는다. 로그인 폼이 값을 한 번 전달하고 지운다. 인증 세션은 서버가 관리한다.
// - 서버가 인증을 확인해 준 응답(authenticated: true)일 때만 로그인 상태가 된다. 접근 거부(401·403)는 로그인·접근 거부 화면으로 돌린다.
// - 로그인 상태와 갱신 기록은 메모리에만 두고 URL·localStorage·sessionStorage·콘솔에 남기지 않는다. 공통 세션(30분 미사용)에 등록되어 만료되면 지운다.
// - 갱신 작업은 한 번에 하나만 실행한다(중복 실행 방지). 진행 상태는 서버 작업을 조회해 표시하며 자동 재요청(POST)은 하지 않는다.
import { adminLogin, getAdminJob, startAdminJob, isAdminDataset } from '@/api/admin'
import { ApiError, fallbackMessage } from '@/api/errors'
import type { AdminDatasetId, AdminJob } from '@/api/types'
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
  /** 이 화면에서 끝난 작업(최신순). 서버의 수집 이력 연동 전까지의 임시 기록이다. */
  history: readonly AdminJob[]
  revision: number
}

const initial = (revision: number, notice: AdminNotice = null): AdminState => ({
  auth: 'signed-out', loginError: null, notice, dataset: null, phase: 'idle', current: null, runError: null, history: [], revision,
})

let state = initial(0)
let controller: AbortController | null = null
let pollTimer: ReturnType<typeof setTimeout> | undefined
let startedAt = 0
let failures = 0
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
  setState(initial(state.revision + 1, notice))
}

const hasData = () => state.auth !== 'signed-out' || state.history.length > 0 || state.current !== null
const unregister = registerSessionPart({ hasData, expire: (reason) => reset(reason) })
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
      await adminLogin(username, password, { signal: token.signal })
      if (controller !== token) return
      setState({ ...state, auth: 'signed-in', loginError: null })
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

/** 화면의 로그인 상태와 갱신 기록을 지운다. 서버 세션 종료(로그아웃 API)는 합의 후 연동한다. */
export function adminSignOut() {
  if (checkSession()) return
  reset()
  touchSession()
}

/** 접근 거부 화면에서 로그인 화면으로 돌아간다. */
export function leaveDenied() {
  if (state.auth === 'denied') reset()
}

export function selectDataset(dataset: AdminDatasetId) {
  if (checkSession() || state.auth !== 'signed-in' || state.phase !== 'idle' || !isAdminDataset(dataset)) return
  setState({ ...state, dataset, runError: null })
  touchSession()
}

function finish(job: AdminJob) {
  stopWork()
  setState({ ...state, phase: 'idle', current: null, runError: null, history: [job, ...state.history].slice(0, MAX_HISTORY) })
}

/** 선택한 데이터 종류의 갱신을 시작한다. 이미 실행 중이면 시작하지 않는다. */
export function runSelectedJob(): boolean {
  const dataset = state.dataset
  if (checkSession() || state.auth !== 'signed-in' || state.phase !== 'idle' || !dataset) return false
  const token = new AbortController()
  controller = token
  startedAt = Date.now()
  failures = 0
  setState({ ...state, phase: 'starting', current: null, runError: null })
  touchSession()
  void (async () => {
    try {
      const job = await startAdminJob(dataset, { signal: token.signal })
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
