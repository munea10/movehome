// 브라우저 탭 메모리의 상담, 생활 조건, 이미지 전달 데이터가 미사용 시간을 공유한다.
// - 탭의 30분 미사용 만료는 이 탭의 데이터만 지운다. 서버 세션은 다른 탭과 공유하므로 서버의 마지막 활동 시간으로만 만료된다.
// - 세션 식별(H3·C1~C7): 서버는 응답 머리글로 그 요청이 쓴 세션의 공개 식별자를 알려 준다(토큰이 아니며 개인정보도 아님).
//   이 탭은 그 식별자에 묶이고(bind), 탭의 데이터는 묶인 세션의 것이다. 요청에는 묶인 세션을 실어 보내 서버가 다른 세션에 쓰지 않게 한다.
//   만료·종료 판단은 시각을 비교하지 않고 "어느 세션이 끝났는가"로 한다. 다른 세션의 늦은 응답·알림은 지금 데이터를 지우지 않는다.
// - 탭 사이에는 세션 식별자와 알림 종류만 보낸다(개인정보·토큰 없음). 종료는 서버가 확인한 뒤에만 다른 탭에 알린다(C5).
// - 세션 시작과 종료는 브라우저 안에서 한 번에 하나씩(Web Locks) 한다. 쿠키 없는 여러 탭이 동시에 세션을 만들지 않는다(C2).
export const IDLE_LIMIT_MS = 30 * 60 * 1000
export type SessionExpiry = 'idle' | 'session-expired'

type SessionPart = {
  hasData: () => boolean
  expire: (reason: SessionExpiry, context: ExpiryContext) => void
  /** 다른 탭이 종료를 시작한 순간의 상태(C7). 종료가 확인되면 이 상태에 속한 것만 지운다. */
  capture?: () => unknown
  /** capture한 상태에 속하는 것(그때 있던 항목, 그때 입력을 고친 것)만 지운다. 없으면 이 부분 전체를 지운다. */
  expireCaptured?: (captured: unknown) => void
}

const isBlank = (value: unknown) =>
  value === undefined || value === null || (typeof value === 'string' ? value.trim() === '' : Array.isArray(value) && value.length === 0)

/**
 * 입력 변경 세대(C7). 다른 탭이 종료를 시작한(ending) 때 내용이 있던 입력 칸이 그 뒤로 한 번이라도 비워졌는지를 기록한다.
 * - 한 번도 비우지 않고 이어 고친 칸은 얼마나 바뀌었든 이전 입력이다(이전 원문·번호가 섞여 있을 수 있다) → 함께 지운다.
 * - 그때 비어 있던 칸, 비운 뒤 새로 쓴 칸만 독립 입력이다 → 남긴다.
 * 글자 유사도나 시각으로 추정하지 않는다. 저장소는 상태를 바꿀 때마다 note()를 부른다(같은 시각의 변경도 상태로 판단).
 */
export function createLineage() {
  let carried: Set<string> | null = null
  return {
    /** 종료 시작 때(capture). 지금 내용이 있는 칸을 '이어지는 중'으로 둔다. 다시 부르면 그때 기준으로 새로 시작한다. */
    start(values: Record<string, unknown>) {
      carried = new Set(Object.keys(values).filter((key) => !isBlank(values[key])))
    },
    /** 상태가 바뀔 때마다. 비워진 칸은 그 뒤로 독립 입력이 된다. */
    note(values: Record<string, unknown>) {
      if (carried) for (const key of [...carried]) if (isBlank(values[key])) carried.delete(key)
    },
    /** 지금 내용이 있는 칸 중 종료 시작 때부터 한 번도 비우지 않고 이어진 칸이 있는지 */
    carries(values: Record<string, unknown>): boolean {
      return carried !== null && [...carried].some((key) => !isBlank(values[key]))
    },
  }
}

export type ExpiryContext = {
  /** 서버 만료가 아니라 사용자가 세션을 명시적으로 종료함(새 질문도 남기지 않는다) */
  ended: boolean
  /** 만료를 알려 준 요청을 보낸 순서. 이때 이미 끝나 있던 것만 이전 세션의 것이다. */
  sentSeq: number
  /** 끝난 세션 대신 새 세션이 시작됨(성공한 응답이 알려 줌). 지금 진행 중인 새 활동(저장 등)은 새 세션으로 이어 간다. */
  replaced?: boolean
}

const parts = new Set<SessionPart>()
let lastActivity = Date.now()
let timer: ReturnType<typeof setTimeout> | undefined
/** 이 탭의 데이터를 만료·종료로 지울 때마다 1 증가. 그 전에 보낸 요청의 응답은 이전 세션의 것이다. */
let generation = 0
/** 요청을 보낼 때마다 1 증가하는 순서 */
let requestSeq = 0
/** 이 탭이 묶인 서버 세션의 공개 식별자 */
let current: string | null = null
/** 끝났다고 알게 된 세션(늦게 도착한 '사용 중' 알림으로 다시 묶이지 않게) */
const closedSessions = new Set<string>()
/** 이 탭이 살아 있는 서버 세션을 마지막으로 확인한 시각 */
let confirmedAt: number | null = null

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

/**
 * 초기화 세대(C2 5차). 서버가 세션 경로 응답 머리글로 알려 주는 브라우저 세대의 공개 값(쿠키 값이 아니고 개인정보 없음).
 * 이 탭이 처음 알게 된 세대를 요청에 실어, 다른 탭이 초기화(세션 종료)한 뒤에는 서버가 이 탭의 이전 데이터로 시작·저장·상담하지 않게 한다.
 * BroadcastChannel·Web Locks가 없어도 동작한다. undefined: 아직 모름(보내지 않음), 'none': 처음 알았을 때 세대가 없었음.
 */
let tabGeneration: string | undefined
export const currentGeneration = () => tabGeneration
const generationListeners = new Set<() => void>()
export function subscribeGeneration(listener: () => void) {
  generationListeners.add(listener)
  return () => { generationListeners.delete(listener) }
}

function setGeneration(next: string) {
  if (next === tabGeneration) return
  tabGeneration = next
  for (const listener of generationListeners) listener()
}

/** 요청을 보낸 시점의 세션 표시. session: 그때 묶여 있던 세션(없으면 null), tabGeneration: 그때의 세대 */
export type SessionMark = { generation: number; seq: number; session: string | null; tabGeneration?: string }
export const sessionMark = (): SessionMark => ({ generation, seq: ++requestSeq, session: current, tabGeneration })

/**
 * 응답의 세대를 반영한다. value: 머리글 값(세션 경로가 아니면 null), reset: 서버가 이 탭의 세대를 초기화 전 것으로 판단함.
 * reset이면 이 탭의 데이터를 모두 지우고(종료로 처리) 새 세대를 쓴다. 그 밖에는 처음 알게 됐을 때와, 같은 세대로 보낸 요청에
 * 서버가 다른(무효화되지 않은) 세대를 알려 줄 때만 바꾼다.
 */
export function noteGeneration(sent: SessionMark, value: string | null, reset: boolean) {
  if (value === null) return
  const next = value === '' ? 'none' : value
  if (reset) {
    if (sent.tabGeneration !== tabGeneration) return // 이미 새 세대로 바꾼 뒤의 늦은 응답
    setGeneration(next)
    expireSession('session-expired', { ended: true, unbind: true })
    // 이 탭의 데이터를 지운 뒤에만 새 세대를 받는다(입력창 잠금이 저절로 풀리게). 세션 시작은 이 확인이 끝난 뒤에 보낸다.
    if (next === 'none') refreshGeneration()
    return
  }
  if (tabGeneration === undefined) setGeneration(next)
  else if (next !== 'none' && sent.tabGeneration === tabGeneration) setGeneration(next)
}
export const currentRequestSeq = () => requestSeq
export const currentSession = () => current

// 초기화(만료·다른 탭 종료)로 세대를 잃은 뒤 새 세대를 받는 확인(조건 조회). api 계층이 등록한다(순환 참조 방지).
let generationCheck: (() => Promise<unknown>) | null = null
let regenerating: Promise<unknown> | null = null
export function registerGenerationCheck(check: () => Promise<unknown>) {
  generationCheck = check
}
function refreshGeneration() {
  if (!generationCheck || regenerating) return
  regenerating = generationCheck().catch(() => undefined).finally(() => { regenerating = null })
}
/** 진행 중인 세대 확인이 끝날 때까지 기다린다(없으면 바로). 세션 시작 전에 부른다. */
export const generationSettled = (): Promise<unknown> => regenerating ?? Promise.resolve()

/** 이전 방식 호환(세션 시작 확인은 이제 응답의 세션 식별자로 한다) */
export function confirmSessionStart(_mark?: SessionMark) {}

/** 서버에서 지금 세션이 살아 있음을 확인함 */
export function noteServerSession() {
  confirmedAt = Date.now()
}

/**
 * 이 시각 이후에 보낸 질문은 만료된 세션의 것일 수 없다(서버는 마지막 활동 30분 뒤에야 만료한다).
 * 살아 있는 세션을 확인한 시각은 모든 성공 응답(상담 포함)으로 갱신한다(C3: 상담만 쓰는 탭은 확인 기록이 없어 이전 질문·사진이 남았다).
 * 이 탭이 서버 세션을 한 번도 확인하지 않았으면 이 탭의 입력은 모두 이 페이지에서 새로 한 것이다.
 */
export const newActivityFrom = () => (confirmedAt === null ? -Infinity : confirmedAt + IDLE_LIMIT_MS)

function bind(id: string, announce: boolean) {
  if (current === id || closedSessions.has(id)) return
  current = id
  if (announce) post({ type: 'active', session: id })
}

/**
 * 성공한 응답의 세션 식별자를 반영한다. 보낼 때와 지금 묶인 세션이 다르면 이전 세션의 응답이므로 반영하지 않는다.
 * closed에 이 탭의 지금 세션이 있으면(예: 만료된 세션 대신 새 세션을 시작함) 이전 세션의 데이터를 지우고 새 세션에 묶는다.
 * 이때 이 요청을 보낼 때 진행 중이던 새 활동(보내는 중인 질문·저장)은 남긴다(B3).
 */
export function noteResponseSession(sent: SessionMark, id: string | null, closed: readonly string[] = []) {
  closed.forEach((value) => closedSessions.add(value))
  if (current !== null && closed.includes(current)) {
    expireSession('session-expired', { sentSeq: sent.seq, unbind: true, replaced: true })
    if (id) bind(id, true)
    if (current === id) noteServerSession()
    return
  }
  // 세션에 묶이지 않은 탭: 쿠키에 남아 있던 이전 세션이 끝났음을 알린다(지울 데이터는 없지만 안내는 한다).
  if (current === null && closed.length && sent.generation === generation) onPreviousClosed()
  if (sent.generation !== generation || sent.session !== current) return
  if (!id) return
  if (current === null) bind(id, true)
  else if (current !== id && !closedSessions.has(id)) {
    // 기대한 세션이 아닌 다른 세션으로 성공했다: 서버가 데이터 없는 중복 세션을 남은 세션으로 합쳤다(C2). 이 탭의 입력은 그대로 두고 옮긴다.
    current = id
    post({ type: 'active', session: id })
  }
  if (current === id) noteServerSession()
}

/** 응답이 이 탭의 지금 세션에 대한 것인지(늦은 이전 세션 응답은 반영하지 않는다) */
export const isCurrent = (sent: SessionMark) => sent.generation === generation && sent.session === current

/** 이전 방식 호환: 서버 재확인은 더 쓰지 않는다(끝난 세션 식별자로 정확히 판단한다, C4). */
export function registerServerCheck(_check: () => Promise<boolean>) {}

/**
 * 서버의 SESSION_EXPIRED 응답을 공통 만료로 처리한다. 지운 경우에만 true.
 * - 끝난 세션 목록에 이 탭의 지금 세션이 있으면 그 세션이 끝난 것이다(언제 보낸 요청이든).
 * - 세션에 묶이지 않은 탭이 묶이지 않은 채 보낸 요청이면 이 탭의 데이터를 지운다(쿠키의 세션이 끝남).
 * - 그 밖(보낸 뒤 다른 세션에 묶였거나 이미 지운 뒤의 응답)은 이전 세션의 늦은 응답이므로 아무것도 지우지 않는다.
 */
export async function handleServerExpiry(sent: SessionMark, closed: readonly string[] = []): Promise<boolean> {
  closed.forEach((id) => closedSessions.add(id))
  if (current !== null && closed.includes(current)) {
    expireSession('session-expired', { sentSeq: sent.seq, unbind: true })
    return true
  }
  if (!isCurrent(sent)) {
    // 세션에 묶이기 전에 보낸 요청이 '쿠키의 이전 세션이 끝났다'고 알려 줌: 지금 데이터는 지우지 않고 안내만 한다.
    if (sent.session === null && sent.generation === generation) onPreviousClosed()
    return false
  }
  if (current !== null) closedSessions.add(current) // 기대한 세션이 없어졌다는 401
  expireSession('session-expired', { sentSeq: sent.seq, unbind: true })
  return true
}

/**
 * 이 탭의 데이터를 지운다. unbind: 서버 세션이 끝났으므로 그 세션에서도 풀린다.
 * 이 탭만의 미사용 만료(idle)는 서버 세션을 끝내지 않으므로(다른 탭이 쓰고 있을 수 있음) 세션에 그대로 묶여 있다.
 */
export function expireSession(
  reason: SessionExpiry,
  { ended = false, sentSeq = Infinity, unbind = reason !== 'idle', replaced = false, only = null as Set<SessionPart> | null } = {},
) {
  generation++
  stopTimer()
  // 초기화 콜백은 사용자 활동을 기록하지 않는다.
  lastActivity = Date.now()
  if (unbind) current = null
  // 새 활동 판단(newActivityFrom)은 지우는 동안 이전 확인 시각을 쓰고, 지운 뒤에 초기화한다.
  for (const part of [...parts]) {
    if (part.hasData() && (only === null || only.has(part))) part.expire(reason, { ended, sentSeq, replaced })
  }
  confirmedAt = null
  if (anyData()) schedule()
}

/** 이전 방식 호환 */
export function markPartSince(_part: SessionPart, _at: number) {}

// ── 탭 사이 알림 ──────────────────────────────────────────
type Message =
  | { type: 'starting'; start: string }
  | { type: 'started'; start: string }
  | { type: 'ending' }
  | { type: 'end-failed' }
  | { type: 'active'; session: string }
  | { type: 'ended'; sessions: string[]; generation?: string }
  | { type: 'conditions'; session: string; cleared?: boolean }
const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('movehome-session')
const post = (message: Message) => channel?.postMessage(message)
let onConditions: (cleared: boolean) => void = () => {}
let onPreviousClosed: () => void = () => {}
/** 이 탭이 묶이기 전에 쿠키의 이전 세션이 끝났다고 알게 됨(conditions-store가 등록해 안내를 띄운다) */
export function registerPreviousClosedListener(listener: () => void) {
  onPreviousClosed = listener
}
/** 같은 세션의 다른 탭이 생활 조건을 저장·삭제했을 때(B5, conditions-store가 등록) */
export function registerConditionsListener(listener: (cleared: boolean) => void) {
  onConditions = listener
}
/** 이전 방식 호환 */
export function registerServerEndedListener(_listener: () => void) {}

const isId = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{16}$/.test(value)
const isStart = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)

// ── 세션 시작 값(C2 4차) ──────────────────────────────────────
// Web Locks가 없으면 다른 탭의 세션 시작과 이 탭의 종료가 겹칠 수 있다. 시작 1회마다 일회용 무작위 값을 만들고(세션 토큰·식별자 아님,
// 저장하지 않음) 진행 중인 동안 다른 탭에 알린다. 종료하는 탭은 그때 진행 중인 시작 값을 서버에 넘겨 무효화하고,
// 종료 시작(ending) 때 이 탭에서 진행 중이던 시작은 종료가 확인되면(ended) 이 탭이 직접 무효화한다(알림이 엇갈려도 막는다).
// 종료가 실패하면(end-failed) 무효화하지 않는다.
const ownStarts = new Set<string>()
const otherStarts = new Set<string>()
/** 다른 탭이 종료를 시작한 순간 이 탭에서 진행 중이던 시작 */
let endingStarts: Set<string> | null = null
let revokeStarts: (starts: string[]) => void = () => {}
const MAX_OTHER_STARTS = 32

export function newStartValue(): string {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('')
}
export function beginStart(start: string) {
  ownStarts.add(start)
  post({ type: 'starting', start })
}
export function finishStart(start: string) {
  ownStarts.delete(start)
  post({ type: 'started', start })
}
/** 지금 진행 중인 이 브라우저의 시작 값(이 탭 + 알림으로 받은 다른 탭) */
export const pendingStarts = () => [...ownStarts, ...otherStarts]
/** 시작 무효화 요청 함수(session-start가 등록한다. 이 모듈은 API 모듈을 가져오지 않는다) */
export function registerStartRevoker(revoker: (starts: string[]) => void) {
  revokeStarts = revoker
}

/** 세션에 묶이지 않은 탭: 다른 탭이 종료를 시작한 순간 데이터가 있던 부분과 그때의 상태(C7) */
let endingParts: Map<SessionPart, unknown> | null = null

channel?.addEventListener('message', ({ data }: MessageEvent<Partial<Message> | null>) => {
  if (data?.type === 'starting' && isStart(data.start)) {
    if (otherStarts.size < MAX_OTHER_STARTS) otherStarts.add(data.start)
    return
  }
  if (data?.type === 'started' && isStart(data.start)) {
    otherStarts.delete(data.start)
    return
  }
  if (data?.type === 'end-failed') {
    endingParts = null // 종료가 실패했다: 그때 기억한 상태로 나중에 지우지 않는다.
    endingStarts = null // 진행 중이던 시작도 그대로 쓴다.
    return
  }
  if (data?.type === 'ending') {
    // 여러 번 받으면 처음 받은 때를 기준으로 한다(그 뒤 시작한 것은 종료 뒤의 새 시작).
    endingStarts ??= new Set(ownStarts)
    // 여러 번 받으면 처음 받은 때를 기준으로 한다(그 뒤 입력은 새 입력).
    if (current === null && endingParts === null) {
      endingParts = new Map([...parts].filter((part) => part.hasData()).map((part) => [part, part.capture?.()]))
    }
    return
  }
  if (data?.type === 'active' && isId(data.session)) {
    // 묶이지 않은 탭만 같은 브라우저의 세션에 묶인다. 이미 다른 세션에 묶였으면 그 세션의 응답으로 판단한다.
    if (current === null) bind(data.session, false)
  } else if (data?.type === 'ended' && Array.isArray(data.sessions)) {
    const starts = endingStarts
    endingStarts = null
    if (starts?.size) revokeStarts([...starts])
    const ended = data.sessions.filter(isId)
    ended.forEach((id) => closedSessions.add(id))
    // 서버가 종료를 확인한 세션에 묶인 탭은 모두 비운다. 아직 세션에 묶이지 않은 탭은 종료를 시작한 때 있던 데이터만 비운다
    // (시작 알림을 받지 못했으면 모두). 알림의 시각이 아니라 이 탭이 알림을 받은 순서로 판단한다.
    const captured = current === null ? endingParts : null
    endingParts = null
    if (captured) {
      // 시작 알림 때 있던 상태에 속한 것만 지운다(그 뒤 새로 쓴 독립 입력은 남긴다).
      for (const [part, snapshot] of captured) {
        // 그 뒤 등록을 해제한 부분(입력을 비움·화면을 떠남)은 그때의 데이터가 이미 없다. 같은 화면이 새로 등록한 부분은
        // 종료 시작 뒤의 새 입력이므로, 이전 등록의 expire()로 지우지 않는다(홈 입력창 C7).
        if (!parts.has(part) || !part.hasData()) continue
        if (part.expireCaptured && snapshot !== undefined) part.expireCaptured(snapshot)
        else part.expire('session-expired', { ended: true, sentSeq: Infinity })
      }
      generation++
      adoptEndedGeneration(data.generation)
      return
    }
    if (current === null ? anyData() : ended.includes(current)) expireSession('session-expired', { ended: true, unbind: true })
    adoptEndedGeneration(data.generation)
  } else if (data?.type === 'conditions' && isId(data.session) && data.session === current) {
    onConditions(data.cleared === true)
  }
})
import.meta.hot?.dispose(() => channel?.close())

/** 종료가 실패했음을 알린다(다른 탭이 기억한 종료 시작 상태를 버린다). */
export function announceSessionEndFailed() {
  post({ type: 'end-failed' })
}

/** 종료를 시작함을 알린다(아무것도 지우지 않는다. 세션에 묶이지 않은 탭이 그때 있던 데이터를 기억한다). */
export function announceSessionEnding() {
  post({ type: 'ending' })
}

/**
 * 서버가 종료를 확인한 세션들을 같은 브라우저의 다른 탭에 알린다(빈 목록이어도 세션에 묶이지 않은 탭은 비운다).
 * 종료 응답으로 받은 새 초기화 세대(공개 값, 쿠키 값 아님)를 함께 알린다. 받은 탭은 종료 전 데이터를 먼저 지운 뒤에만 이 세대로 바꾼다.
 * 그래서 종료 뒤 그 탭에서 새로 입력한 내용의 첫 저장이 '초기화 전 탭'으로 거부되지 않는다(서버의 세대 확인은 그대로).
 */
export function announceSessionEnd(sessions: string[]) {
  sessions.forEach((id) => closedSessions.add(id))
  post({ type: 'ended', sessions, ...(tabGeneration && tabGeneration !== 'none' ? { generation: tabGeneration } : {}) })
}

const GENERATION_VALUE = /^[0-9a-f]{16,128}$/
/** 종료 알림의 새 세대로 바꾼다. 위에서 이 탭의 종료 전 데이터를 이미 지운 뒤에만 부른다. */
function adoptEndedGeneration(value: unknown) {
  if (typeof value === 'string' && GENERATION_VALUE.test(value)) setGeneration(value)
}

/** 서버가 끝낸 세션에서 풀린다(이 탭이 직접 종료한 경우). */
export function releaseSession(id: string) {
  closedSessions.add(id)
  if (current === id) current = null
}

/** 같은 세션의 다른 탭에 생활 조건이 바뀌었음을 알린다(값은 보내지 않는다. 받은 탭이 서버에서 다시 읽는다). */
export function announceConditions(cleared: boolean) {
  if (current) post({ type: 'conditions', session: current, cleared })
}

// ── 세션 시작·종료 순서(C2) ────────────────────────────────────
type Locks = { request: <T>(name: string, callback: () => Promise<T>) => Promise<T> }
const locks = (globalThis.navigator as { locks?: Locks } | undefined)?.locks

/** 같은 브라우저의 모든 탭에서 세션 시작·종료를 한 번에 하나씩 한다(Web Locks가 없으면 이 탭 안에서만). */
let localQueue: Promise<unknown> = Promise.resolve()
export function withSessionLock<T>(task: () => Promise<T>): Promise<T> {
  if (locks) return locks.request('movehome-session', task)
  const run = localQueue.then(task, task)
  localQueue = run.catch(() => undefined)
  return run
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
