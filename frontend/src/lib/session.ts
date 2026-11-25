// 브라우저 탭 메모리의 상담, 생활 조건, 이미지 전달 데이터가 미사용 시간을 공유한다.
// - 탭의 30분 미사용 만료는 이 탭의 데이터만 지운다. 서버 세션은 다른 탭과 공유하므로 서버의 마지막 활동 시간으로만 만료된다.
// - 명시적 세션 종료는 다른 탭에도 알린다. 탭 사이에는 종료 단계와 시각만 보내고 개인정보·토큰은 보내지 않는다.
//   시각보다 뒤에 생긴 데이터는 새 세션의 것이므로, 늦게 도착한 알림으로 지우지 않는다.
export const IDLE_LIMIT_MS = 30 * 60 * 1000
export type SessionExpiry = 'idle' | 'session-expired'

type SessionPart = {
  hasData: () => boolean
  expire: (reason: SessionExpiry, context: ExpiryContext) => void
}

export type ExpiryContext = {
  /** 서버 만료가 아니라 사용자가 세션을 명시적으로 종료함(새 질문도 남기지 않는다) */
  ended: boolean
  /** 만료를 알려 준 요청을 보낸 순서. 이때 이미 끝나 있던 것만 이전 세션의 것이다. */
  sentSeq: number
}

const parts = new Set<SessionPart>()
let lastActivity = Date.now()
let timer: ReturnType<typeof setTimeout> | undefined
/** 이 탭의 데이터를 만료·종료로 지울 때마다 1 증가. 그 전에 보낸 요청의 응답은 이전 세션의 것이다. */
let generation = 0
/** 서버가 세션 시작을 확인해 줄 때마다 1 증가. 같은 세션일 수도 있으므로(멱등), 이것만으로 세션이 바뀌었다고 보지 않는다. */
let starts = 0
/** 요청을 보낼 때마다 1 증가하는 순서 */
let requestSeq = 0
/** 이 탭이 살아 있는 서버 세션을 마지막으로 확인한 시각 */
let confirmedAt: number | null = null
/** 각 부분에 데이터가 생긴 시각 */
const since = new Map<SessionPart, number>()

export function registerSessionPart(part: SessionPart) {
  parts.add(part)
  return () => {
    parts.delete(part)
    since.delete(part)
    schedule()
  }
}

const anyData = () => [...parts].some((part) => part.hasData())

function stopTimer() {
  clearTimeout(timer)
  timer = undefined
}

function schedule() {
  stopTimer()
  for (const part of parts) {
    if (!part.hasData()) since.delete(part)
    else if (!since.has(part)) since.set(part, Date.now())
  }
  if (anyData()) {
    timer = setTimeout(() => {
      timer = undefined
      if (!checkSession()) schedule()
    }, Math.max(0, lastActivity + IDLE_LIMIT_MS - Date.now()))
  }
}

/** 요청으로 세션 데이터가 생긴 경우에도 마지막 사용자 활동을 기준으로 확인한다. */
export { schedule as scheduleSessionCheck }

/** 요청을 보낸 시점의 세션 표시 */
export type SessionMark = { generation: number; starts: number; seq: number }
export const sessionMark = (): SessionMark => ({ generation, starts, seq: ++requestSeq })
export const currentRequestSeq = () => requestSeq

/** 서버가 세션 시작을 확인함. 요청을 보낸 뒤 이 탭이 만료·종료됐으면 이전 세션의 응답이므로 반영하지 않는다. */
export function confirmSessionStart(mark: SessionMark) {
  if (mark.generation === generation) starts++
}

/** 서버에 저장했거나 서버에서 불러와, 지금 서버 세션이 살아 있음을 확인함 */
export function noteServerSession() {
  confirmedAt = Date.now()
}

/** 이 시각 이후에 보낸 질문은 만료된 세션의 것일 수 없다(서버는 마지막 활동 30분 뒤에야 만료한다). */
export const newActivityFrom = () => (confirmedAt === null ? -Infinity : confirmedAt + IDLE_LIMIT_MS)

/** 지금 서버 세션이 살아 있는지 서버에 다시 묻는 함수(conditions-store가 등록) */
let serverCheck: () => Promise<boolean> = async () => false
export function registerServerCheck(check: () => Promise<boolean>) {
  serverCheck = check
}

/**
 * 서버의 SESSION_EXPIRED 응답을 공통 만료로 처리한다. 이전 세션에서 보낸 요청의 응답이면 아무것도 지우지 않고 false.
 * 요청을 보낸 뒤 세션 시작이 있었으면 새 세션인지 같은 세션인지 알 수 없으므로 서버에 다시 확인한다.
 */
export async function handleServerExpiry(sent: SessionMark): Promise<boolean> {
  while (sent.generation === generation && sent.starts !== starts) {
    const checked = starts
    if (await serverCheck()) return false
    if (checked === starts) break
  }
  if (sent.generation !== generation) return false
  expireSession('session-expired', { sentSeq: sent.seq })
  return true
}

/** before를 주면 그 시각까지 생긴 데이터만 지운다(다른 탭의 종료 알림). */
export function expireSession(reason: SessionExpiry, { ended = false, before = Infinity, sentSeq = Infinity } = {}) {
  const targets = [...parts].filter((part) => part.hasData() && (since.get(part) ?? -Infinity) <= before)
  if (before !== Infinity && targets.length === 0) return
  generation++
  stopTimer()
  // 초기화 콜백은 사용자 활동을 기록하지 않는다.
  lastActivity = Date.now()
  for (const part of targets) {
    since.delete(part)
    if (part.hasData()) part.expire(reason, { ended, sentSeq })
  }
  confirmedAt = null
  if (anyData()) schedule()
}

/** 새 세션에 저장한 데이터로 표시한다. 그 전의 종료 알림이 늦게 와도 지우지 않는다. */
export function markPartSince(part: SessionPart, at: number) {
  since.set(part, at)
}

// ── 탭 사이 알림 ──────────────────────────────────────────
/** ending: 종료를 시작함(다른 탭은 즉시 비운다), ended: 서버가 종료를 확인함. at은 종료를 시작한 시각 */
type EndStage = 'ending' | 'ended'
const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('movehome-session')
let onServerEnded: () => void = () => {}
/** 다른 탭의 종료를 서버가 확인한 뒤, 남아 있는 저장값이 새 세션의 것인지 확인하는 함수(conditions-store가 등록) */
export function registerServerEndedListener(listener: () => void) {
  onServerEnded = listener
}
channel?.addEventListener('message', ({ data }: MessageEvent<{ stage?: EndStage; at?: unknown } | null>) => {
  if (typeof data?.at !== 'number') return
  // ending을 받지 못했어도 ended에서 같은 기준으로 지운다.
  expireSession('session-expired', { ended: true, before: data.at })
  if (data.stage === 'ended') onServerEnded()
})
import.meta.hot?.dispose(() => channel?.close())

/** 세션 종료를 같은 브라우저의 다른 탭에 알린다. */
export function announceSessionEnd(stage: EndStage, at: number) {
  channel?.postMessage({ stage, at })
}

export function checkSession(): boolean {
  if (!anyData() || Date.now() - lastActivity < IDLE_LIMIT_MS) return false
  expireSession('idle')
  return true
}

/** 프로그램에서 상태를 바꾸는 사용자 동작은 변경 전에 checkSession을 거친다. */
export function touchSession() {
  lastActivity = Date.now()
  schedule()
}

function onUserActivity(event: Event) {
  if (!event.isTrusted) return
  const key = event instanceof KeyboardEvent ? event.key : ''
  if (['Shift', 'Control', 'Alt', 'Meta'].includes(key)) return
  const expired = checkSession()
  touchSession()

  // 만료를 발견한 편집 이벤트에 이전 입력 문자열이 섞여 있으면 전파하지 않는다.
  const target = event.target
  const editsText = target instanceof Element &&
    target.matches('textarea, input:not([type=radio]):not([type=checkbox]):not([type=button]), [contenteditable=true]')
  if (expired && (event.type === 'beforeinput' || event.type === 'input' || event.type === 'change' ||
    (editsText && event.type === 'keydown' && key !== 'Tab' && key !== 'Escape'))) {
    event.preventDefault()
    event.stopPropagation()
  }
}

if (typeof document !== 'undefined') {
  const observer = new AbortController()
  const options = { capture: true, signal: observer.signal }
  for (const event of ['click', 'keydown', 'beforeinput', 'input', 'change']) {
    document.addEventListener(event, onUserActivity, options)
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') checkSession()
  }, options)
  window.addEventListener('pageshow', () => void checkSession(), options)
  window.addEventListener('popstate', () => void checkSession(), options)
  import.meta.hot?.dispose(() => {
    observer.abort()
    parts.clear()
    stopTimer()
  })
}
