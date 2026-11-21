// 브라우저 탭 메모리의 상담, 생활 조건, 이미지 전달 데이터가 미사용 시간을 공유한다.
export const IDLE_LIMIT_MS = 30 * 60 * 1000
export type SessionExpiry = 'idle' | 'session-expired'

type SessionPart = {
  hasData: () => boolean
  expire: (reason: SessionExpiry) => void
}

const parts = new Set<SessionPart>()
let lastActivity = Date.now()
let timer: ReturnType<typeof setTimeout> | undefined

export function registerSessionPart(part: SessionPart) {
  parts.add(part)
  return () => {
    parts.delete(part)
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
  if (anyData()) {
    timer = setTimeout(() => {
      timer = undefined
      if (!checkSession()) schedule()
    }, Math.max(0, lastActivity + IDLE_LIMIT_MS - Date.now()))
  }
}

/** 요청으로 세션 데이터가 생긴 경우에도 마지막 사용자 활동을 기준으로 확인한다. */
export { schedule as scheduleSessionCheck }

export function expireSession(reason: SessionExpiry) {
  stopTimer()
  // 초기화 콜백은 사용자 활동을 기록하지 않는다.
  lastActivity = Date.now()
  for (const part of parts) {
    if (part.hasData()) part.expire(reason)
  }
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
