// 세션 만료·종료·늦은 응답 회귀 테스트(FR-005·006, NFR-003). 실행: npm test
// - 새 의존성 없이 Vite의 SSR 로더로 실제 소스를 불러오고 Node 내장 테스트 러너로 실행한다(실제 API 모드).
// - 서버는 API_CONTRACT의 세션 계약을 흉내 낸 가짜 fetch이며, 응답이 도착하는 시점을 테스트가 직접 정한다.
// - 탭마다 모듈을 새로 불러와 메모리를 나누고, 쿠키와 BroadcastChannel만 공유한다. 모든 값은 합성 데이터다.
import assert from 'node:assert/strict'
import { after, afterEach, before, beforeEach, describe, test } from 'node:test'
import { mkdtempSync, realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'vite'

// Windows에서 작업 폴더의 드라이브 문자 대소문자(c: / C:)가 다르면 Vite가 같은 파일을 두 모듈로 불러 탭 상태가 갈라진다.
// (Git Bash에서 세션 테스트 13~16건이 실패한 원인.) 실제 경로 표기로 고정한다.
const ROOT = realpathSync.native(process.cwd())

const MIN = 60_000
const CONDITIONS = '/api/session/conditions'
const SESSION = '/api/session'
const DRAFT = { workLocation: '서면역', householdType: 'single', housingType: 'jeonse', jeonse: '10000', facilities: ['park'], district: '부산진구' }
const EXPIRED = { code: 'SESSION_EXPIRED', message: '', retryable: false }
const STORED = { workLocation: '연산동', householdType: 'couple', housingType: 'jeonse', budget: { depositMax: 20000, monthlyRentMax: null }, facilities: ['library'] }

let vite
let now
let realNow
let backend
let messages
let channels

before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  process.env.VITE_MOCK_DISABLE = ''
  process.env.VITE_API_BASE_URL = 'http://backend.test'
  vite = await createServer({ root: ROOT, cacheDir: mkdtempSync(join(tmpdir(), 'movehome-vite-')), server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
})
after(async () => { await vite?.close() })

/** 같은 브라우저의 탭 사이 통신. 보낸 쪽에는 전달하지 않고, 보낸 내용을 모두 기록한다. */
/** 다른 탭의 종료 알림이 늦게 도착한 상황 */
const deliver = (channel, data) => channel.handlers.forEach((handler) => handler({ data }))

class FakeChannel {
  constructor(name) {
    this.name = name
    this.handlers = []
    channels.push(this)
  }
  addEventListener(type, handler) { if (type === 'message') this.handlers.push(handler) }
  postMessage(data) {
    messages.push(data)
    for (const other of channels) {
      if (other !== this && other.name === this.name) other.handlers.forEach((handler) => handler({ data }))
    }
  }
  close() {}
}

/** 세션 계약을 따르는 가짜 서버와 브라우저 쿠키. 쿠키는 보낼 때 실리고, Set-Cookie는 응답이 도착한 때 적용된다. */
class Backend {
  constructor() {
    this.jar = new Set()
    this.sessions = new Map()
    this.expired = new Set()
    this.log = []
    this.holds = []
    this.seq = 0
    this.saves = 0
    this.serverAhead = 0
    this.honorAbort = true
    this.override = null
    this.sentHeaders = []
  }

  /** 다음 method+path 요청의 응답을 붙잡아 둔다. arrived: 서버가 처리함, release(): 브라우저에 전달 */
  hold(method, path, stage = 'response') {
    const hold = { method, path, stage }
    hold.arrived = new Promise((resolve) => { hold.arrive = resolve })
    hold.gate = new Promise((resolve) => { hold.release = resolve })
    this.holds.push(hold)
    return hold
  }
  /** 다음 요청이 서버에 도착하지 못하게 붙잡아 둔다. arrived: 브라우저가 보냄, release(): 서버에 전달 */
  holdRequest(method, path) { return this.hold(method, path, 'request') }

  count(method, path) { return this.log.filter((entry) => entry === `${method} ${path}`).length }
  time() { return Date.now() + this.serverAhead }
  live(tokens) {
    const found = [...tokens].filter((t) => this.sessions.has(t)).map((t) => ({ token: t, ...this.sessions.get(t) }))
    found.sort((x, y) => y.saved - x.saved || x.created - y.created)
    return found[0]?.token ?? null
  }
  /** 지금 브라우저 쿠키로 쓰는 세션 */
  get cookie() { return this.live(this.jar) }
  /** 지금 쿠키로 서버에 실제로 남아 있는 조건 */
  get serverConditions() { return this.sessions.get(this.cookie)?.conditions ?? null }

  create(conditions = null) {
    // 토큰을 그대로 공개 식별자로 쓴다(실제 서버의 공개 식별자 형식: 16자리 16진수).
    const token = (++this.seq).toString(16).padStart(16, '0')
    this.sessions.set(token, { conditions, at: this.time(), created: this.seq, saved: conditions ? ++this.saves : 0 })
    return token
  }
  open(conditions) {
    const token = this.create(conditions)
    this.jar.add(token)
    return token
  }

  /**
   * 실제 서버의 세션 식별 계약을 흉내 낸다. expected: 요청 머리글 X-MoveHome-Session.
   * 응답에는 쓴 세션(X-MoveHome-Session)과 끝난 세션(X-MoveHome-Session-Closed)을 싣는다.
   */
  process(method, path, body, tokens, expected) {
    const json = (status, value) => ({ status, body: JSON.stringify(value) })
    const custom = this.override?.(method, path, body)
    if (custom) return { ...json(custom.status, custom.body), headers: custom.headers ?? {} }
    for (const token of tokens) {
      if (this.sessions.has(token) && this.time() - this.sessions.get(token).at >= 30 * MIN) {
        this.sessions.delete(token)
        this.expired.add(token)
      }
    }
    const drop = tokens.filter((t) => !this.sessions.has(t))
    const closed = [...drop]
    let token = this.live(tokens)
    if (expected && path !== SESSION) {
      token = tokens.includes(expected) && this.sessions.has(expected) ? expected : null
      if (!token && !closed.includes(expected)) closed.push(expected)
    }
    const session = this.sessions.get(token)
    if (session) session.at = this.time()
    const headers = (id) => ({ 'X-MoveHome-Session': id ?? '', ...(closed.length ? { 'X-MoveHome-Session-Closed': closed.join(',') } : {}) })
    const expiredReply = () => ({ ...json(401, EXPIRED), drop, headers: headers(null) })
    if (path === SESSION && method === 'POST') {
      if (session) return { status: 204, drop, headers: headers(token) }
      const created = this.create()
      return { status: 204, drop, add: created, headers: headers(created) }
    }
    if (path === CONDITIONS && method === 'GET') {
      if (!session && (expected || tokens.some((t) => this.expired.has(t)))) return expiredReply()
      return { ...json(200, { conditions: session?.conditions ?? null }), drop, headers: headers(token) }
    }
    if (path === CONDITIONS && method === 'PUT') {
      if (!session) return expiredReply()
      session.conditions = body
      session.saved = ++this.saves
      return { status: 204, drop, headers: headers(token) }
    }
    if (path === CONDITIONS && method === 'DELETE') {
      if (expected) {
        if (!session) return expiredReply()
        session.conditions = null
      } else {
        for (const t of tokens) if (this.sessions.has(t)) this.sessions.get(t).conditions = null
      }
      return { status: 204, drop, headers: headers(token) }
    }
    if (path === SESSION && method === 'DELETE') {
      const ended = tokens.filter((t) => this.sessions.has(t) || this.expired.has(t))
      for (const t of tokens) {
        this.sessions.delete(t)
        this.expired.delete(t)
      }
      return { status: 204, drop: tokens, headers: { 'X-MoveHome-Session': '', ...(ended.length ? { 'X-MoveHome-Session-Closed': ended.join(',') } : {}) } }
    }
    if (path === '/api/chat/conversation/reset') return { status: 204, drop, headers: headers(token) }
    return json(501, { code: 'NOT_IMPLEMENTED', message: '', retryable: false })
  }

  fetch = async (url, init) => {
    const path = new URL(url).pathname
    const { method, signal } = init
    signal?.throwIfAborted()
    this.log.push(`${method} ${path}`)
    const tokens = [...this.jar]
    const hold = this.holds.find((h) => h.method === method && h.path === path)
    if (hold) this.holds.splice(this.holds.indexOf(hold), 1)
    const wait = async () => {
      hold.arrive()
      const aborted = new Promise((_, reject) => {
        if (this.honorAbort) signal?.addEventListener('abort', () => reject(signal.reason), { once: true })
      })
      await Promise.race([hold.gate, aborted])
    }
    await Promise.resolve()
    // 요청을 붙잡은 동안 취소돼도 서버에는 나중에 도착할 수 있다.
    const body = init.body ? JSON.parse(init.body) : undefined
    const expected = init.headers?.['X-MoveHome-Session'] ?? null
    this.sentHeaders.push(expected)
    let result
    if (hold?.stage === 'request') {
      const delivered = hold.gate.then(() => { result = this.process(method, path, body, tokens, expected) })
      await wait()
      await delivered
    } else {
      result = this.process(method, path, body, tokens, expected)
      if (hold) await wait()
    }
    for (const t of result.drop ?? []) this.jar.delete(t)
    if (result.add) this.jar.add(result.add)
    return new Response(result.status === 204 ? null : result.body, { status: result.status, headers: { 'Content-Type': 'application/json', ...(result.headers ?? {}) } })
  }
}

async function openTab() {
  vite.moduleGraph.invalidateAll()
  const load = (path) => vite.ssrLoadModule(path)
  return {
    session: await load('/src/lib/session.ts'),
    conditions: await load('/src/lib/conditions-store.ts'),
    chat: await load('/src/lib/chat-store.ts'),
    client: await load('/src/api/client.ts'),
    schools: await load('/src/lib/schools-store.ts'),
    benefits: await load('/src/lib/benefits-store.ts'),
  }
}

async function settle(rounds = 40) {
  for (let i = 0; i < rounds; i++) await new Promise((resolve) => setImmediate(resolve))
}

async function saveIn(tab, draft = DRAFT) {
  tab.conditions.updateDraft(draft)
  assert.deepEqual(tab.conditions.saveConditions(), { ok: true, changed: true })
  await settle()
}

const isEmptyTab = (tab) => {
  const { saved, draft, savedKey } = tab.conditions.getConditionsState()
  return saved === null && savedKey === '' && draft.workLocation === '' && draft.facilities.length === 0
}

beforeEach(() => {
  realNow = Date.now
  now = 1_800_000_000_000
  Date.now = () => now
  messages = []
  channels = []
  globalThis.BroadcastChannel = FakeChannel
  backend = new Backend()
  globalThis.fetch = backend.fetch
})
afterEach(() => { Date.now = realNow })

describe('문제 1: 공유 서버 세션과 다중 탭', () => {
  test('비활성 탭의 로컬 만료가 활성 탭의 서버 세션과 조건을 지우지 않는다', async () => {
    const active = await openTab()
    await saveIn(active)
    const idle = await openTab()
    idle.conditions.ensureConditionsRestored()
    await settle()
    assert.equal(idle.conditions.getConditionsState().saved.workLocation, '서면역')

    // 활성 탭은 방금 저장했고, 비활성 탭의 시계만 31분 앞선다.
    now += 31 * MIN
    backend.sessions.get(backend.cookie).at = now
    assert.equal(idle.session.checkSession(), true)
    await settle()

    assert.equal(backend.count('DELETE', SESSION), 0)
    assert.equal(backend.serverConditions.workLocation, '서면역')
    assert.equal(active.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.ok(isEmptyTab(idle))
    assert.equal(idle.conditions.getConditionsState().notice, 'idle')
    // 탭의 만료는 다른 탭에 알리지 않는다(종료 알림 없음. 세션 사용·조건 변경 알림은 개인정보 없이 식별자만 보낸다).
    assert.deepEqual(messages.filter((m) => m.type === 'ended'), [])
    assert.ok(messages.every((m) => Object.keys(m).every((k) => ['type', 'session', 'cleared', 'sessions', 'start'].includes(k))))
    // 세션 시작 값(C2 4차)은 시작 1회의 일회용 무작위 값뿐이다(입력 값·토큰이 아님).
    assert.ok(messages.filter((m) => 'start' in m).every((m) => /^[0-9a-f]{32}$/.test(m.start) && ['starting', 'started'].includes(m.type)))
  })

  test('로컬 만료 때 그 탭의 상담·생활 조건·학교 입력을 모두 지운다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    tab.chat.setChatDraft('합성 상담 초안')
    tab.schools.setSchoolDraft('합성 주소')
    tab.chat.stageHomeQuestion('합성 홈 질문')
    now += 30 * MIN
    tab.session.checkSession()
    await settle()
    assert.ok(isEmptyTab(tab))
    assert.equal(tab.chat.getChatState().draft, '')
    assert.equal(tab.chat.getChatState().notice, 'idle')
    assert.equal(tab.chat.acceptHomeQuestion(), false)
    assert.equal(tab.schools.getSchoolState().draft, '')
  })

  test('로컬 만료 뒤에도 같은 탭에서 다시 저장할 수 있고 공유 세션을 이어 쓴다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const token = backend.cookie
    now += 31 * MIN
    backend.sessions.get(token).at = now
    tab.session.checkSession()
    await settle()
    await saveIn(tab, { ...DRAFT, workLocation: '연산동' })
    assert.equal(backend.cookie, token)
    assert.equal(backend.serverConditions.workLocation, '연산동')
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '연산동')
  })

  test('서버 세션은 서버의 마지막 활동 기준으로 만료된다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    now += 31 * MIN
    tab.session.checkSession()
    await settle()
    const reloaded = await openTab()
    reloaded.conditions.ensureConditionsRestored()
    await settle()
    assert.ok(isEmptyTab(reloaded))
    assert.equal(reloaded.conditions.getConditionsState().notice, 'session-expired')
    assert.equal(backend.sessions.size, 0)
  })

  // C5로 바뀐 점: 이전에는 종료를 시작하자마자('ending') 다른 탭을 비웠다. 서버가 실패하면 다른 탭만 잘못 지워지므로
  // 이제 다른 탭은 서버가 종료를 확인한 뒤('ended', 끝난 세션 식별자) 비운다. 종료한 탭은 여전히 즉시 비운다.
  test('명시적 세션 종료는 서버가 확인한 뒤 같은 세션의 다른 탭에 반영되고, 세션 식별자 외에는 공유하지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    const id = backend.cookie
    const b = await openTab()
    b.conditions.ensureConditionsRestored()
    b.chat.setChatDraft('합성 상담 초안')
    await settle()
    assert.equal(b.conditions.getConditionsState().saved.workLocation, '서면역')

    const hold = backend.hold('DELETE', SESSION)
    const ended = a.conditions.endSession()
    assert.ok(isEmptyTab(a), '종료한 탭은 즉시 비운다')
    await hold.arrived
    assert.equal(b.chat.getChatState().draft, '합성 상담 초안', '서버가 확인하기 전에는 다른 탭을 지우지 않는다')
    assert.deepEqual(messages.filter((m) => m.type === 'ended'), [])
    hold.release()
    assert.equal(await ended, true)
    await settle()
    assert.ok(isEmptyTab(b), '확인 뒤 다른 탭도 비운다')
    assert.equal(b.chat.getChatState().draft, '')
    assert.equal(backend.sessions.size, 0)
    assert.deepEqual(messages.filter((m) => m.type === 'ended'), [{ type: 'ended', sessions: [id] }])
    // 알림을 받은 탭이 다시 종료·알림을 보내지 않는다.
    assert.equal(backend.count('DELETE', SESSION), 1)
  })

  test('서버가 종료를 확인하지 못하면 실패로 알리고, 다른 탭의 상태를 지우지 않는다(C5)', async () => {
    const a = await openTab()
    await saveIn(a)
    const b = await openTab()
    b.conditions.ensureConditionsRestored()
    b.chat.setChatDraft('다른 탭 초안')
    await settle()
    backend.override = (method, path) => (method === 'DELETE' && path === SESSION ? { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } } : null)
    assert.equal(await a.conditions.endSession(), false)
    await settle()
    assert.ok(isEmptyTab(a))
    assert.equal(a.conditions.getConditionsState().endFailed, true, '다시 시도할 수 있게 실패를 표시한다')
    assert.deepEqual(messages.filter((m) => m.type === 'ended'), [])
    assert.equal(b.chat.getChatState().draft, '다른 탭 초안')
    assert.equal(b.conditions.getConditionsState().saved.workLocation, '서면역')
    // 다시 시도하면 종료된다.
    backend.override = null
    assert.equal(await a.conditions.endSession(), true)
    await settle()
    assert.equal(a.conditions.getConditionsState().endFailed, false)
    assert.ok(isEmptyTab(b))
    // 다시 저장할 수 있다.
    backend.override = null
    await saveIn(a)
    assert.equal(backend.serverConditions.workLocation, '서면역')
  })

  test('진행 중인 저장이 멈춰 있어도 종료는 바로 서버에 도착하고, 늦은 저장은 거부된다(B1)', async () => {
    const a = await openTab()
    await saveIn(a)
    const b = await openTab()
    const hold = backend.holdRequest('PUT', CONDITIONS)
    b.conditions.updateDraft({ ...DRAFT, workLocation: '늦은역' })
    b.conditions.saveConditions()
    await hold.arrived
    assert.equal(await a.conditions.endSession(), true)
    assert.equal(backend.sessions.size, 0)
    hold.release()
    await settle()
    assert.equal(backend.sessions.size, 0)
    assert.equal(backend.serverConditions, null)
    assert.ok(isEmptyTab(b))
  })

  test('같은 탭에서 종료 뒤의 새 저장은 종료가 끝난 다음 새 세션에 저장된다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const hold = backend.holdRequest('DELETE', SESSION)
    const ended = tab.conditions.endSession()
    await hold.arrived
    await saveIn(tab, { ...DRAFT, workLocation: '새역' })
    assert.equal(tab.conditions.getConditionsState().saving, true)
    hold.release()
    assert.equal(await ended, true)
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '새역')
    assert.equal(backend.serverConditions.workLocation, '새역')
  })

  test('늦게 도착한 종료 알림은 그 뒤에 시작한 새 세션의 데이터를 지우지 않는다(B2·C7)', async () => {
    const a = await openTab()
    await saveIn(a)
    a.chat.setChatDraft('새 초안')
    // 같은 시각에 도착해도, 다른(이전) 세션의 종료이면 지우지 않는다. 시각이 아니라 세션 식별자로 판단한다.
    deliver(channels[0], { type: 'ended', sessions: ['00000000000000ff'] })
    await settle()
    assert.equal(a.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.equal(a.chat.getChatState().draft, '새 초안')
    assert.equal(backend.serverConditions.workLocation, '서면역')
  })

  // C7로 바뀐 점: 이전에는 알림의 시각보다 먼저 만든 데이터를 지웠다(같은 시각·시계 차이에서 새 데이터가 지워졌다).
  // 이제 이 탭이 묶인 세션의 종료일 때만 그 세션의 데이터 전부를 지우고, 다른 세션의 종료는 무시한다.
  test('종료 알림은 이 탭이 묶인 세션의 것일 때만 지운다', async () => {
    const a = await openTab()
    a.chat.setChatDraft('저장 전 초안')
    await saveIn(a)
    deliver(channels[0], { type: 'ended', sessions: ['00000000000000ff'] })
    await settle()
    assert.equal(a.chat.getChatState().draft, '저장 전 초안')
    assert.equal(a.conditions.getConditionsState().saved.workLocation, '서면역')
    deliver(channels[0], { type: 'ended', sessions: [backend.cookie] })
    await settle()
    assert.equal(a.chat.getChatState().draft, '')
    assert.ok(isEmptyTab(a))
  })

  test('종료가 확인됐을 때 그 세션의 저장값은 화면에서도 지우고, 그 뒤 요청은 끝난 세션에 쓰지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    const id = backend.cookie
    backend.sessions.clear()
    deliver(channels[0], { type: 'ended', sessions: [id] })
    await settle()
    assert.ok(isEmptyTab(a))
    await saveIn(a, { ...DRAFT, workLocation: '새역' })
    assert.notEqual(backend.cookie, id)
    assert.equal(backend.serverConditions.workLocation, '새역')
  })

  test('형식이 다른 알림은 무시한다', async () => {
    const a = await openTab()
    await saveIn(a)
    for (const data of [null, 'session-ended', {}, { stage: 'ended' }, { stage: 'ended', at: 'x' }, { type: 'ended' }, { type: 'ended', sessions: 'x' },
      { type: 'ended', sessions: ['../x'] }, { type: 'active', session: 1 }, { type: 'conditions', session: '0000000000000001', cleared: 'yes' }]) deliver(channels[0], data)
    await settle()
    assert.equal(a.conditions.getConditionsState().saved.workLocation, '서면역')
  })

  test('다른 탭의 종료 알림은 진행 중이던 복원 응답도 무효로 만든다', async () => {
    const a = await openTab()
    await saveIn(a)
    const b = await openTab()
    backend.honorAbort = false
    const hold = backend.hold('GET', CONDITIONS)
    b.conditions.ensureConditionsRestored()
    await hold.arrived
    await a.conditions.endSession()
    hold.release()
    await settle()
    assert.ok(isEmptyTab(b))
  })
})

describe('문제 2: SESSION_EXPIRED와 늦은 응답', () => {
  test('복원 요청의 401 SESSION_EXPIRED가 상담 입력 초안만 있는 탭도 지운다', async () => {
    backend.open(STORED)
    now += 31 * MIN
    const tab = await openTab()
    const hold = backend.hold('GET', CONDITIONS)
    tab.conditions.ensureConditionsRestored()
    tab.chat.setChatDraft('합성 상담 초안')
    await hold.arrived
    hold.release()
    await settle()
    assert.equal(tab.chat.getChatState().draft, '')
    assert.equal(tab.chat.getChatState().notice, 'session-expired')
    const { notice, restore } = tab.conditions.getConditionsState()
    assert.deepEqual([notice, restore], ['session-expired', 'done'])
  })

  test('어느 API의 SESSION_EXPIRED든 생활 조건과 상담 초안을 지운다', async () => {
    for (const call of [
      (tab) => tab.client.apiGet('/api/data-sources').catch(() => {}),
      (tab) => tab.client.apiDelete(CONDITIONS).catch(() => {}),
      (tab) => tab.chat.askChat('합성 질문'),
    ]) {
      backend = new Backend()
      globalThis.fetch = backend.fetch
      const tab = await openTab()
      await saveIn(tab)
      tab.chat.setChatDraft('합성 상담 초안')
      backend.override = () => ({ status: 401, body: { code: 'SESSION_EXPIRED', message: '', retryable: false } })
      call(tab)
      await settle()
      assert.ok(isEmptyTab(tab))
      assert.equal(tab.chat.getChatState().draft, '')
      // 만료를 알게 된 새 질문만 남고(다시 보내기 가능), 이전 대화는 없다.
      const { turns } = tab.chat.getChatState()
      assert.ok(turns.every((turn) => turn.query === '합성 질문' && tab.chat.isRetryableTurn(turn)) && turns.length <= 1)
      assert.equal(tab.conditions.getConditionsState().notice, 'session-expired')
    }
  })

  test('UNAUTHORIZED 등 다른 401은 세션 만료로 처리하지 않는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    backend.override = () => ({ status: 401, body: { code: 'UNAUTHORIZED', message: '', retryable: false } })
    await assert.rejects(tab.client.apiGet('/api/data-sources'), { code: 'UNAUTHORIZED' })
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '서면역')
  })

  for (const honorAbort of [true, false]) {
    test(`탭 만료 뒤 도착한 복원 200 응답을 버린다(요청 취소 ${honorAbort ? '적용' : '미적용'})`, async () => {
      backend.honorAbort = honorAbort
      backend.open(STORED)
      const tab = await openTab()
      tab.chat.setChatDraft('합성 상담 초안')
      const hold = backend.hold('GET', CONDITIONS)
      tab.conditions.ensureConditionsRestored()
      await hold.arrived
      now += 31 * MIN
      tab.session.checkSession()
      hold.release()
      await settle()
      assert.ok(isEmptyTab(tab))
      assert.notEqual(tab.conditions.getConditionsState().notice, 'restored')
      assert.equal(tab.chat.getChatState().draft, '')
    })

    test(`조건 초기화 뒤 도착한 복원 200 응답을 버린다(요청 취소 ${honorAbort ? '적용' : '미적용'})`, async () => {
      backend.honorAbort = honorAbort
      backend.open(STORED)
      const tab = await openTab()
      const hold = backend.hold('GET', CONDITIONS)
      tab.conditions.ensureConditionsRestored()
      await hold.arrived
      tab.conditions.resetConditions()
      hold.release()
      await settle()
      assert.ok(isEmptyTab(tab))
      assert.equal(backend.serverConditions, null)
      assert.equal(tab.conditions.getConditionsState().notice, 'reset')
    })

    test(`저장을 시작하면 이전 세션의 늦은 복원 401이 새 세션과 새 쿠키를 지우지 않는다(요청 취소 ${honorAbort ? '적용' : '미적용'})`, async () => {
      backend.honorAbort = honorAbort
      backend.open(STORED)
      now += 31 * MIN
      const tab = await openTab()
      const hold = backend.hold('GET', CONDITIONS)
      tab.conditions.ensureConditionsRestored()
      await hold.arrived // 서버는 이미 만료로 처리했고 401(쿠키 삭제)이 늦게 온다.
      tab.conditions.updateDraft(DRAFT)
      tab.conditions.saveConditions()
      await settle()
      hold.release()
      await settle()
      const state = tab.conditions.getConditionsState()
      assert.equal(state.saved?.workLocation, '서면역')
      assert.equal(state.saving, false)
      assert.equal(backend.serverConditions?.workLocation, '서면역', '새 쿠키가 남아 있어야 한다')
    })
  }

  test('확인 중 절전 등으로 30분이 지난 뒤 도착한 복원 응답을 버린다(만료 확인 이벤트가 없어도)', async () => {
    backend.open(STORED)
    const tab = await openTab()
    const hold = backend.hold('GET', CONDITIONS)
    tab.conditions.ensureConditionsRestored()
    await hold.arrived
    now += 31 * MIN
    hold.release()
    await settle()
    assert.ok(isEmptyTab(tab))
    assert.equal(tab.conditions.getConditionsState().notice, null, '지운 조건이 없으므로 삭제 안내를 하지 않는다')
  })

  test('새로 저장한 뒤 도착한 이전 요청의 만료 응답은 새 세션을 지우지 않는다', async () => {
    const tab = await openTab()
    const hold = backend.hold('GET', '/api/old')
    backend.override = (method, path) => (path === '/api/old' ? { status: 401, body: { code: 'SESSION_EXPIRED', message: '', retryable: false } } : null)
    const old = tab.client.apiGet('/api/old')
    const rejected = assert.rejects(old, { code: 'ABORTED' })
    await hold.arrived
    await saveIn(tab)
    tab.chat.setChatDraft('새 초안')
    hold.release()
    await rejected
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.equal(tab.chat.getChatState().draft, '새 초안')
  })

  test('탭 만료 전 요청의 늦은 만료 응답은 만료 뒤 새로 입력한 값을 지우지 않는다', async () => {
    const tab = await openTab()
    tab.chat.setChatDraft('이전 초안')
    const hold = backend.hold('GET', '/api/old')
    backend.override = (method, path) => (path === '/api/old' ? { status: 401, body: { code: 'SESSION_EXPIRED', message: '', retryable: false } } : null)
    const old = tab.client.apiGet('/api/old').catch((error) => error)
    await hold.arrived
    now += 31 * MIN
    tab.session.checkSession()
    tab.chat.setChatDraft('새 초안')
    hold.release()
    assert.equal((await old).code, 'ABORTED')
    assert.equal(tab.chat.getChatState().draft, '새 초안')
  })

  test('만료 전 상담·학교 요청의 늦은 성공·실패 응답이 되살아나지 않는다', async () => {
    const tab = await openTab()
    backend.honorAbort = false
    const chat = backend.hold('POST', '/api/chat')
    const schools = backend.hold('POST', '/api/schools/search')
    tab.chat.askChat('합성 질문')
    tab.schools.setSchoolDraft('합성 동네')
    tab.schools.submitSchoolSearch()
    await Promise.all([chat.arrived, schools.arrived])
    now += 31 * MIN
    tab.session.checkSession()
    chat.release()
    schools.release()
    await settle()
    assert.equal(tab.chat.getChatState().turns.length, 0)
    assert.equal(tab.schools.getSchoolState().status, 'idle')
  })

  test('순서를 기다리던 저장은 만료되면 서버로 보내지 않는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const hold = backend.hold('DELETE', CONDITIONS)
    tab.conditions.resetConditions()
    tab.conditions.updateDraft({ ...DRAFT, workLocation: '대기역' })
    tab.conditions.saveConditions()
    await hold.arrived
    const puts = backend.count('PUT', CONDITIONS)
    now += 31 * MIN
    tab.session.checkSession()
    hold.release()
    await settle()
    assert.equal(backend.count('PUT', CONDITIONS), puts)
    assert.ok(isEmptyTab(tab))
  })

  test('저장 중 세션이 종료되어 서버가 401을 주면 저장됨으로 표시하지 않는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    backend.override = (method) => (method === 'PUT' ? { status: 401, body: { code: 'SESSION_EXPIRED', message: '', retryable: false } } : null)
    tab.conditions.updateDraft({ workLocation: '연산동' })
    tab.conditions.saveConditions()
    await settle()
    const state = tab.conditions.getConditionsState()
    assert.ok(isEmptyTab(tab))
    assert.deepEqual([state.saving, state.notice], [false, 'session-expired'])
    // 그 뒤의 새 저장은 정상 동작한다.
    backend.override = null
    await saveIn(tab, { ...DRAFT, workLocation: '동래역' })
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '동래역')
    assert.equal(backend.serverConditions.workLocation, '동래역')
  })

  test('만료 뒤 늦게 성공한 저장은 화면에 되살리지 않는다', async () => {
    const tab = await openTab()
    const hold = backend.hold('PUT', CONDITIONS)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await hold.arrived
    now += 31 * MIN
    tab.session.checkSession()
    hold.release()
    await settle()
    assert.ok(isEmptyTab(tab))
    assert.equal(tab.conditions.getConditionsState().saveCount, 0)
  })
})

const answer = (query) => ({ status: 200, body: { messageId: 'm1', intent: 'settlement', noEvidence: false, answer: `답변 ${query}`, sources: [{ title: '출처', provider: '부산', url: 'https://example.org/', baseDate: null }], result: null } })

describe('B3: 만료 뒤 새로 보낸 질문', () => {
  async function fromHome(tab, text = '합성 새 질문') {
    assert.equal(tab.chat.stageHomeQuestion(text), true)
    tab.chat.acceptHomeQuestion() // 상담 화면 진입: 질문을 보내고 조건 복원을 시작한다.
    tab.conditions.ensureConditionsRestored()
  }

  test('이전 세션의 401이 새 질문을 지우지 않고, 답변이 정상 표시된다(중복 전송 없음)', async () => {
    backend.open(STORED)
    now += 31 * MIN
    const tab = await openTab()
    backend.override = (method, path) => (path === '/api/chat' ? answer('새') : null)
    const chat = backend.hold('POST', '/api/chat')
    await fromHome(tab)
    await chat.arrived
    await settle()
    assert.equal(tab.conditions.getConditionsState().notice, 'session-expired')
    assert.deepEqual(tab.chat.getChatState().turns.map((t) => [t.query, t.status]), [['합성 새 질문', 'pending']])
    chat.release()
    await settle()
    const [turn] = tab.chat.getChatState().turns
    assert.deepEqual([turn.status, turn.response?.answer], ['done', '답변 새'])
    assert.equal(backend.count('POST', '/api/chat'), 1)
    assert.ok(isEmptyTab(tab))
  })

  test('상담 응답이 조회 401보다 먼저 끝나도(성공·오류 모두) 새 질문과 결과가 남는다', async () => {
    for (const reply of [answer('빠른'), { status: 501, body: { code: 'NOT_IMPLEMENTED', message: '', retryable: false } }]) {
      backend = new Backend()
      globalThis.fetch = backend.fetch
      backend.open(STORED)
      now += 31 * MIN
      const tab = await openTab()
      backend.override = (method, path) => (path === '/api/chat' ? reply : null)
      const get = backend.hold('GET', CONDITIONS)
      await fromHome(tab)
      await get.arrived
      await settle()
      const status = tab.chat.getChatState().turns[0].status
      assert.equal(status, reply.status === 200 ? 'done' : 'error')
      get.release()
      await settle()
      assert.equal(tab.conditions.getConditionsState().notice, 'session-expired')
      assert.deepEqual(tab.chat.getChatState().turns.map((t) => [t.query, t.status]), [['합성 새 질문', status]])
    }
  })

  test('새 질문 자체가 401을 받으면 남겨 두고 사용자가 다시 보낼 수 있다(자동 재전송 없음)', async () => {
    const tab = await openTab()
    await saveIn(tab)
    tab.chat.setChatDraft('이전 초안')
    let expired = true
    backend.override = (method, path) => (path !== '/api/chat' ? null : expired ? { status: 401, body: EXPIRED } : answer('재'))
    tab.chat.askChat('합성 질문')
    await settle()
    const [turn] = tab.chat.getChatState().turns
    assert.deepEqual([turn.query, turn.status, turn.error.code], ['합성 질문', 'error', 'SESSION_EXPIRED'])
    assert.ok(tab.chat.isRetryableTurn(turn))
    assert.equal(tab.chat.getChatState().draft, '')
    assert.ok(isEmptyTab(tab))
    assert.equal(backend.count('POST', '/api/chat'), 1)
    expired = false
    assert.equal(tab.chat.retryChat(turn.id), true)
    await settle()
    assert.equal(tab.chat.getChatState().turns[0].response.answer, '답변 재')
    assert.equal(backend.count('POST', '/api/chat'), 2)
  })

  test('만료 전 대화·초안은 지우고 새 질문만 남긴다', async () => {
    const tab = await openTab()
    backend.override = (method, path) => (path === '/api/chat' ? answer('전') : null)
    tab.chat.askChat('이전 질문')
    await settle()
    assert.equal(tab.chat.getChatState().turns[0].status, 'done')
    const chat = backend.hold('POST', '/api/chat')
    tab.chat.askChat('새 질문')
    tab.chat.setChatDraft('입력 중')
    await chat.arrived
    backend.override = (method, path) => (path === '/api/old' ? { status: 401, body: EXPIRED } : path === '/api/chat' ? answer('후') : null)
    await tab.client.apiGet('/api/old').catch(() => {})
    assert.deepEqual(tab.chat.getChatState().turns.map((t) => t.query), ['새 질문'])
    assert.equal(tab.chat.getChatState().draft, '')
    chat.release()
    await settle()
    assert.deepEqual(tab.chat.recentContext().map((t) => t.query), ['새 질문'])
  })

  test('홈에서 보냈지만 아직 전송하지 않은 새 질문도 남기고, 만료된 세션 때의 질문은 지운다', async () => {
    const fresh = await openTab()
    fresh.chat.setChatDraft('초안이 있어 자동 전송되지 않음')
    fresh.chat.stageHomeQuestion('합성 새 질문')
    fresh.chat.acceptHomeQuestion()
    backend.override = () => ({ status: 401, body: EXPIRED })
    await fresh.client.apiGet('/api/old').catch(() => {})
    assert.deepEqual(fresh.chat.getChatState().homeQuestions.map((q) => q.text), ['합성 새 질문'])
    assert.equal(fresh.chat.getChatState().draft, '')

    backend = new Backend()
    globalThis.fetch = backend.fetch
    const old = await openTab()
    await saveIn(old) // 살아 있는 세션을 확인한 뒤 30분 안에 보낸 질문
    old.chat.setChatDraft('초안')
    old.chat.stageHomeQuestion('합성 이전 질문')
    old.chat.acceptHomeQuestion()
    backend.override = () => ({ status: 401, body: EXPIRED })
    await old.client.apiGet('/api/old').catch(() => {})
    assert.deepEqual(old.chat.getChatState().homeQuestions, [])
  })

  test('탭 유휴 만료와 명시적 종료는 답변을 기다리던 질문도 지운다', async () => {
    for (const end of [
      (tab) => { now += 31 * MIN; tab.session.checkSession() },
      (tab) => tab.conditions.endSession(),
      () => deliver(channels.at(-1), { type: 'ended', sessions: [backend.cookie] }),  // 다른 탭에서 확인된 종료
    ]) {
      backend = new Backend()
      globalThis.fetch = backend.fetch
      const tab = await openTab()
      backend.override = (method, path) => (path === '/api/chat' ? answer('늦은') : null)
      const chat = backend.hold('POST', '/api/chat')
      tab.chat.askChat('합성 질문')
      await chat.arrived
      end(tab)
      chat.release()
      await settle()
      assert.deepEqual(tab.chat.getChatState().turns, [])
    }
  })
})

describe('B4: 같은 세션의 정당한 만료와 이전 세션의 늦은 만료', () => {
  test('같은 세션에 저장한 뒤 그 세션이 실제로 만료되면, 저장 전에 보낸 조회의 401도 만료로 처리한다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    tab.chat.setChatDraft('합성 초안')
    const hold = backend.holdRequest('GET', CONDITIONS)
    const late = tab.client.apiGet(CONDITIONS).catch((error) => error)
    await hold.arrived
    const token = backend.cookie
    await saveIn(tab, { ...DRAFT, workLocation: '연산동' })
    assert.equal(backend.cookie, token, '같은 세션에 저장')
    backend.serverAhead = 31 * MIN // 서버 시계만 진행
    hold.release()
    await late
    await settle()
    assert.ok(isEmptyTab(tab))
    assert.equal(tab.conditions.getConditionsState().notice, 'session-expired')
    assert.equal(tab.chat.getChatState().draft, '')
  })

  test('새 세션을 시작한 뒤 도착한 이전 세션의 401은 새 세션을 지우지 않는다', async () => {
    backend.open(STORED)
    const tab = await openTab()
    const hold = backend.hold('GET', CONDITIONS)
    backend.serverAhead = 31 * MIN
    const late = tab.client.apiGet(CONDITIONS).catch((error) => error)
    await hold.arrived
    await saveIn(tab)
    tab.chat.setChatDraft('새 초안')
    hold.release()
    assert.equal((await late).code, 'ABORTED')
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.equal(tab.chat.getChatState().draft, '새 초안')
    assert.equal(backend.serverConditions.workLocation, '서면역')
  })

  test('새 세션 시작과 저장 사이에 도착한 이전 401도 저장이 끝난 뒤 확인한다', async () => {
    backend.open(STORED)
    const tab = await openTab()
    const get = backend.hold('GET', CONDITIONS)
    backend.serverAhead = 31 * MIN
    const late = tab.client.apiGet(CONDITIONS).catch((error) => error)
    await get.arrived
    const put = backend.hold('PUT', CONDITIONS)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await put.arrived
    get.release()
    await settle()
    put.release()
    assert.equal((await late).code, 'ABORTED')
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved?.workLocation, '서면역')
  })

  test('이미 무효가 된 저장 응답은 세션 표시를 바꾸지 않는다', async () => {
    const tab = await openTab()
    const post = backend.hold('POST', SESSION)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await post.arrived
    now += 31 * MIN
    tab.session.checkSession()
    const { generation, starts } = tab.session.sessionMark()
    post.release()
    await settle()
    const after = tab.session.sessionMark()
    assert.deepEqual([after.generation, after.starts], [generation, starts])
    assert.equal(backend.count('PUT', CONDITIONS), 0, '만료 뒤에는 조건을 보내지 않는다')
  })

  test('다시 확인하지 못하면(네트워크 실패) 만료로 처리해 개인정보를 남기지 않는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const hold = backend.holdRequest('GET', CONDITIONS)
    const late = tab.client.apiGet(CONDITIONS).catch((error) => error)
    await hold.arrived
    await saveIn(tab, { ...DRAFT, workLocation: '연산동' })
    let first = true
    backend.override = (method, path) => {
      if (path !== CONDITIONS) return null
      if (first) { first = false; return { status: 401, body: EXPIRED } }
      return { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } }
    }
    hold.release()
    await late
    await settle()
    assert.ok(isEmptyTab(tab))
  })
})

describe('정상 흐름과 삭제 범위', () => {
  test('저장 → 새로고침 복원 → 초기화', async () => {
    const tab = await openTab()
    await saveIn(tab)
    assert.equal(tab.conditions.getConditionsState().saveCount, 1)
    const reloaded = await openTab()
    reloaded.conditions.ensureConditionsRestored()
    await settle()
    const restored = reloaded.conditions.getConditionsState()
    assert.deepEqual([restored.notice, restored.restore, restored.draft.workLocation], ['restored', 'done', '서면역'])
    assert.equal(reloaded.benefits.getBenefitState().filter.district, '부산진구')
    reloaded.conditions.resetConditions()
    await settle()
    assert.ok(isEmptyTab(reloaded))
    assert.equal(backend.serverConditions, null)
    assert.equal(backend.sessions.size, 1, '조건 초기화는 세션을 끝내지 않는다')
    assert.equal(backend.count('DELETE', SESSION), 0)
  })

  test('세션이 없으면 복원은 조용히 끝나고 새 저장이 세션을 만든다', async () => {
    const tab = await openTab()
    tab.conditions.ensureConditionsRestored()
    await settle()
    const state = tab.conditions.getConditionsState()
    assert.deepEqual([state.restore, state.notice, state.saved], ['done', null, null])
    assert.equal(backend.sessions.size, 0)
    await saveIn(tab)
    assert.equal(backend.sessions.size, 1)
  })

  test('복원하는 동안 시작한 입력은 덮어쓰지 않는다', async () => {
    backend.open(STORED)
    const tab = await openTab()
    const hold = backend.hold('GET', CONDITIONS)
    tab.conditions.ensureConditionsRestored()
    await hold.arrived
    tab.conditions.updateDraft({ workLocation: '입력중' })
    hold.release()
    await settle()
    const state = tab.conditions.getConditionsState()
    assert.deepEqual([state.draft.workLocation, state.saved.workLocation], ['입력중', '연산동'])
  })

  test('복원 실패 뒤 다시 시도할 수 있다', async () => {
    backend.open(STORED)
    const tab = await openTab()
    backend.override = () => ({ status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } })
    tab.conditions.ensureConditionsRestored()
    await settle()
    assert.equal(tab.conditions.getConditionsState().restore, 'error')
    backend.override = null
    tab.conditions.retryRestore()
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '연산동')
  })

  test('저장 실패는 저장됨으로 표시하지 않고 다시 저장할 수 있다', async () => {
    const tab = await openTab()
    backend.override = () => ({ status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } })
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved, null)
    assert.ok(tab.conditions.getConditionsState().saveError)
    backend.override = null
    tab.conditions.saveConditions()
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '서면역')
  })

  test('저장 직후 초기화하면 저장 다음에 삭제가 서버에 도착한다', async () => {
    const tab = await openTab()
    const hold = backend.hold('PUT', CONDITIONS)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await hold.arrived
    tab.conditions.resetConditions()
    hold.release()
    await settle()
    assert.equal(backend.serverConditions, null)
    assert.deepEqual(backend.log.slice(-2), [`PUT ${CONDITIONS}`, `DELETE ${CONDITIONS}`])
  })

  test('새 대화는 대화만, 조건 초기화는 조건만, 세션 종료는 모두 지운다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    tab.chat.setChatDraft('합성 초안')
    tab.chat.resetChat()
    assert.equal(tab.chat.getChatState().draft, '')
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.equal(backend.serverConditions.workLocation, '서면역')

    tab.chat.setChatDraft('합성 초안 2')
    tab.conditions.resetConditions()
    await settle()
    assert.equal(tab.chat.getChatState().draft, '합성 초안 2')
    assert.equal(backend.sessions.size, 1)

    await saveIn(tab)
    assert.equal(await tab.conditions.endSession(), true)
    assert.ok(isEmptyTab(tab))
    assert.equal(tab.chat.getChatState().draft, '')
    assert.equal(backend.sessions.size, 0)
    // 종료 뒤의 새 활동은 새 세션을 만든다.
    await saveIn(tab)
    assert.equal(backend.sessions.size, 1)
  })
})

describe('상담의 최근 대화 전달(FR-005)', () => {
  const sent = []
  beforeEach(() => {
    sent.length = 0
    const inner = backend.fetch
    globalThis.fetch = (url, init) => {
      if (new URL(url).pathname === '/api/chat') sent.push(JSON.parse(init.body))
      return inner(url, init)
    }
    // 가짜 서버: 세션마다 대화 식별자를 하나 주고, 새 대화(식별자 없음)면 새로 만든다.
    let next = 0
    backend.override = (method, path, raw) => {
      if (path !== '/api/chat') return null
      const body = typeof raw === 'string' ? JSON.parse(raw) : raw ?? {}
      const reply = answer('합성 010-1234-5678')
      reply.body.conversationId = body.conversationId ?? `conv_${String(++next).padStart(20, '0')}`
      return reply
    }
  })
  const ask = async (tab, text) => {
    assert.equal(tab.chat.askChat(text), true)
    await settle()
  }

  test('끝난 대화만 최근 5개까지 가린 값으로 보낸다', async () => {
    const tab = await openTab()
    for (let i = 1; i <= 7; i++) await ask(tab, `질문${i} 010-1234-5678`)
    assert.equal('history' in sent[0], false)
    assert.match(sent[0].conversationId, /^[A-Za-z0-9_-]{16,64}$/) // 첫 질문부터 탭이 정한 새 대화 식별자
    assert.equal(sent[1].history.length, 1)
    assert.ok(sent.every((body) => body.conversationId === sent[0].conversationId))
    assert.deepEqual(sent[6].history.map((h) => h.query), [2, 3, 4, 5, 6].map((i) => `질문${i} [번호 숨김]`))
    assert.ok(sent[6].history.every((h) => h.answer === '답변 합성 [번호 숨김]'))
    assert.ok(!JSON.stringify(sent).includes('1234-5678'))
    assert.deepEqual(Object.keys(sent[6]).sort(), ['conversationId', 'history', 'query'])
  })

  test('새 대화·세션 종료·미사용 만료 뒤에는 이전 대화를 보내지 않는다', async () => {
    const tab = await openTab()
    await ask(tab, '이전 질문')
    const before = sent.at(-1)
    tab.chat.resetChat()
    await ask(tab, '새 대화 질문')
    assert.equal('history' in sent.at(-1), false)
    assert.notEqual(sent.at(-1).conversationId, before.conversationId) // 이전 대화 식별자도 버린다.
    const afterReset = sent.at(-1).conversationId
    await saveIn(tab)
    assert.equal(await tab.conditions.endSession(), true)
    await ask(tab, '종료 뒤 질문')
    assert.equal('history' in sent.at(-1), false)
    assert.notEqual(sent.at(-1).conversationId, afterReset)
    const afterEnd = sent.at(-1).conversationId
    now += 31 * MIN
    tab.chat.checkChatIdle()
    await ask(tab, '만료 뒤 질문')
    assert.equal('history' in sent.at(-1), false)
    assert.notEqual(sent.at(-1).conversationId, afterEnd)
  })

  test('서버가 대화 식별자를 주지 않으면(세션 없음) 이전 대화를 보내지 않는다', async () => {
    const tab = await openTab()
    backend.override = (method, path) => (path === '/api/chat' ? answer('합성') : null)
    await ask(tab, '첫 질문')
    await ask(tab, '이어지는 질문')
    assert.equal('history' in sent.at(-1), false) // 서버가 대화를 받아들였다고 확인하지 않았으므로 이전 대화를 보내지 않는다
  })

  test('새 대화 뒤 늦게 도착한 이전 답변은 화면과 맥락에 남지 않는다', async () => {
    const tab = await openTab()
    const hold = backend.hold('POST', '/api/chat')
    assert.equal(tab.chat.askChat('이전 질문'), true)
    await hold.arrived
    tab.chat.resetChat()
    hold.release()
    await settle()
    assert.equal(tab.chat.getChatState().turns.length, 0)
    const old = sent.at(-1)?.conversationId
    await ask(tab, '새 질문')
    assert.equal('history' in sent.at(-1), false)
    assert.notEqual(sent.at(-1).conversationId, old) // 늦은 응답의 대화를 이어 가지 않는다.
  })
})

describe('세션 식별과 수명주기(H3·C1~C7·B5·B7, 2026-11-27)', () => {
  /** 실제 브라우저처럼 모든 탭이 함께 쓰는 Web Locks(이름 하나에 한 번에 한 작업) */
  function shareLocks() {
    const queues = new Map()
    globalThis.navigator = { locks: { request(name, task) {
      const run = (queues.get(name) ?? Promise.resolve()).then(task, task)
      queues.set(name, run.catch(() => undefined))
      return run
    } } }
  }
  afterEach(() => { delete globalThis.navigator })

  test('생활 조건 없는 새 브라우저의 연속 상담 7회: 이전 대화 0,1,2,3,4,5,5턴', async () => {
    const tab = await openTab()
    const sent = []
    let next = 0
    backend.override = (method, path, body) => {
      if (path !== '/api/chat') return null
      sent.push(body)
      const reply = answer('합성')
      reply.body.conversationId = body.conversationId ?? `conv_${String(++next).padStart(20, '0')}`
      return reply
    }
    for (let i = 1; i <= 7; i++) {
      assert.equal(tab.chat.askChat(`질문${i}`), true)
      await settle()
    }
    assert.deepEqual(sent.map((b) => b.history?.length ?? 0), [0, 1, 2, 3, 4, 5, 5])
    assert.equal(backend.count('POST', SESSION), 1, '첫 질문 전에 익명 세션을 한 번 연다')
    assert.equal(backend.serverConditions, null)
  })

  test('쿠키 없는 여러 탭이 동시에 시작해도 세션은 하나다(C2)', async () => {
    shareLocks()
    const tabs = [await openTab(), await openTab(), await openTab()]
    tabs.forEach((tab, i) => { tab.conditions.updateDraft({ ...DRAFT, workLocation: `역${i}` }); tab.conditions.saveConditions() })
    await settle(80)
    assert.equal(backend.sessions.size, 1)
    assert.equal(backend.jar.size, 1)
    // 종료하면 그 하나가 끝나고 살아남는 세션·조건이 없다.
    assert.equal(await tabs[0].conditions.endSession(), true)
    await settle()
    assert.equal(backend.sessions.size, 0)
    assert.ok(tabs.every(isEmptyTab))
  })

  test('이전 세션에서 시작해 늦게 도착한 저장은 새 세션의 조건을 덮어쓰지 않는다(C1)', async () => {
    const a = await openTab()
    await saveIn(a)
    const old = backend.cookie
    const hold = backend.holdRequest('PUT', CONDITIONS)
    a.conditions.updateDraft({ ...DRAFT, workLocation: '이전역' })
    a.conditions.saveConditions()
    await hold.arrived // 이전 세션 식별자를 실은 저장이 아직 서버에 도착하지 않았다.
    backend.sessions.delete(old)
    backend.expired.add(old)
    const b = await openTab()
    await saveIn(b, { ...DRAFT, workLocation: '새역' })
    hold.release()
    await settle()
    assert.equal(backend.serverConditions.workLocation, '새역')
    assert.equal(b.conditions.getConditionsState().saved.workLocation, '새역')
  })

  test('새 세션을 시작한 뒤 도착한 이전 세션의 401은 새 입력을 지우지 않는다(C4·재확인 요청 없음)', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const old = backend.cookie
    const get = backend.hold('GET', CONDITIONS)
    tab.conditions.retryRestore()
    void tab.client.apiGet('/api/session/conditions').catch(() => {})
    await get.arrived
    // 그 사이 이전 세션이 끝나고 같은 탭이 새 세션에 저장했다.
    backend.sessions.delete(old)
    backend.expired.add(old)
    await saveIn(tab, { ...DRAFT, workLocation: '새역' })
    const gets = backend.count('GET', CONDITIONS)
    backend.override = (method, path) => (method === 'GET' && path === CONDITIONS ? { status: 401, body: EXPIRED, headers: { 'X-MoveHome-Session-Closed': old } } : null)
    get.release()
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved.workLocation, '새역')
    assert.equal(backend.count('GET', CONDITIONS), gets, '확인하려고 서버에 다시 묻지 않는다')
  })

  test('묶인 뒤의 모든 요청은 그 세션 식별자를 싣는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const id = backend.cookie
    backend.sentHeaders.length = 0
    tab.conditions.resetConditions()
    await settle()
    assert.ok(backend.sentHeaders.length > 0 && backend.sentHeaders.every((h) => h === id))
  })

  test('같은 세션의 다른 탭에 저장·초기화가 반영된다(B5, 값은 탭 사이로 보내지 않음)', async () => {
    const a = await openTab()
    await saveIn(a)
    const b = await openTab()
    b.conditions.ensureConditionsRestored()
    await settle()
    await saveIn(a, { ...DRAFT, workLocation: '동래역' })
    await settle()
    assert.equal(b.conditions.getConditionsState().saved.workLocation, '동래역')
    assert.equal(b.conditions.getConditionsState().draft.workLocation, '동래역')
    assert.ok(messages.every((m) => !JSON.stringify(m).includes('동래역')))
    b.conditions.updateDraft({ workLocation: '고치는중' }) // 다른 탭에서 고치던 입력은 덮어쓰지 않는다
    a.conditions.resetConditions()
    await settle()
    assert.equal(b.conditions.getConditionsState().saved, null)
    assert.equal(b.conditions.getConditionsState().draft.workLocation, '고치는중')
  })

  test('느린 복원을 취소한 저장이 실패하면 서버 값을 다시 불러온다(B7)', async () => {
    backend.open(STORED)
    const tab = await openTab()
    const slow = backend.hold('GET', CONDITIONS)
    tab.conditions.ensureConditionsRestored()
    await slow.arrived
    backend.override = (method, path) => (method === 'PUT' && path === CONDITIONS ? { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } } : null)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await settle()
    slow.release()
    backend.override = null
    await settle()
    const state = tab.conditions.getConditionsState()
    assert.ok(state.saveError !== null && state.saving === false, '저장 실패를 알린다')
    assert.equal(state.saved?.workLocation, '연산동', '실패한 저장 뒤 서버에 남은 값을 다시 불러온다')
    assert.equal(state.draft.workLocation, '서면역', '입력 중인 초안은 덮어쓰지 않는다')
  })

  test('새 대화는 서버에도 이전 대화를 무효로 요청한다', async () => {
    const tab = await openTab()
    const sentIds = []
    backend.override = (method, path, body) => {
      if (path !== '/api/chat') return null
      sentIds.push(body.conversationId)
      const reply = answer('합성')
      reply.body.conversationId = body.conversationId
      return reply
    }
    tab.chat.askChat('질문')
    await settle()
    const resets = []
    backend.override = (method, path, body) => (path === '/api/chat/conversation/reset' ? (resets.push(body), { status: 204, body: null }) : null)
    tab.chat.resetChat()
    await settle()
    assert.deepEqual(resets, [{ conversationId: sentIds[0] }])
  })

  test('첫 응답 전에 새 대화를 누르면 그 대화를 서버에서 취소하고 늦은 응답은 반영하지 않는다(H3, Codex 3차)', async () => {
    const tab = await openTab()
    const resets = []
    const ids = []
    backend.override = (method, path, body) => {
      if (path === '/api/chat/conversation/reset') { resets.push(body.conversationId); return { status: 204, body: null } }
      if (path !== '/api/chat') return null
      ids.push(body.conversationId)
      const reply = answer('늦은')
      reply.body.conversationId = body.conversationId
      return reply
    }
    const chat = backend.hold('POST', '/api/chat')
    assert.equal(tab.chat.askChat('첫 질문'), true)
    await chat.arrived // 첫 응답(대화 식별자)이 아직 오지 않았다
    tab.chat.resetChat()
    await settle()
    assert.deepEqual(resets, ids, '응답 전에도 그 대화를 서버에서 초기화 요청한다')
    chat.release()
    await settle()
    assert.equal(tab.chat.getChatState().turns.length, 0)
    assert.equal(tab.chat.askChat('새 질문'), true)
    await settle()
    assert.notEqual(ids.at(-1), ids[0])
  })

  test('세션 종료 뒤 보낸 상담·저장은 이전 세션 식별자를 싣지 않는다', async () => {
    const tab = await openTab()
    await saveIn(tab)
    const old = backend.cookie
    assert.equal(await tab.conditions.endSession(), true)
    backend.sentHeaders.length = 0
    await saveIn(tab, { ...DRAFT, workLocation: '새역' })
    assert.ok(!backend.sentHeaders.includes(old))
    assert.notEqual(backend.cookie, old)
  })
})

test('종료를 시작한 뒤 세션에 묶이지 않은 탭에서 새로 만든 데이터는 종료 확인 알림으로 지우지 않는다(C7)', async () => {
  const a = await openTab()
  await saveIn(a)
  const c = await openTab() // 아직 서버와 통신하지 않은 탭
  c.chat.setChatDraft('종료 전 초안')
  const hold = backend.hold('DELETE', SESSION)
  const ended = a.conditions.endSession()
  await hold.arrived
  c.schools.setSchoolDraft('종료 시작 뒤 새 입력')
  hold.release()
  assert.equal(await ended, true)
  await settle()
  assert.equal(c.chat.getChatState().draft, '', '종료 시작 전의 데이터는 지운다')
  assert.equal(c.schools.getSchoolState().draft, '종료 시작 뒤 새 입력')
})

describe('C7(3차): 종료 시작 뒤의 입력', () => {
  async function ending(a, c, during) {
    const hold = backend.hold('DELETE', SESSION)
    const ended = a.conditions.endSession()
    await hold.arrived
    await during()
    hold.release()
    assert.equal(await ended, true)
    await settle()
  }

  test('ending 뒤 독립 초안을 새로 쓰면 남기고, 그때 있던 초안을 고친 것은 지운다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    c.chat.setChatDraft('종료 전 상담 초안')
    c.schools.setSchoolDraft('종료 전 주소')
    await ending(a, c, async () => {
      c.chat.setChatDraft('종료 전 상담 초안에 덧붙임') // 이전 원문을 고침 → 지운다
      c.schools.setSchoolDraft('') // 지우고
      c.schools.setSchoolDraft('완전히 새 주소') // 새로 씀 → 남긴다
    })
    assert.equal(c.chat.getChatState().draft, '')
    assert.equal(c.schools.getSchoolState().draft, '완전히 새 주소')
  })

  test('이전 원문의 앞뒤를 함께 고쳐도 비운 적이 없으면 이전 입력으로 보고 지운다(유사도 추정이 아닌 변경 세대)', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    c.chat.setChatDraft('전화 010-0000-0000 주소 합성동')
    c.schools.setSchoolDraft('합성 이전 주소 1')
    c.conditions.updateDraft({ ...DRAFT, workLocation: '합성 이전 근무지' })
    await ending(a, c, async () => {
      c.chat.setChatDraft('연락 010-0000-0000 주소 합성리') // 앞(전화→연락)과 뒤를 함께 고침: 공통 접두·포함 관계 없음
      c.schools.setSchoolDraft('X합성 이전 주소 2')
      c.conditions.updateDraft({ workLocation: '근무지 합성 이전' })
    })
    assert.equal(c.chat.getChatState().draft, '', '고친 이전 상담 초안(이전 번호 포함)은 남지 않는다')
    assert.equal(c.schools.getSchoolState().draft, '')
    assert.equal(c.conditions.getConditionsState().draft.workLocation, '')
  })

  test('종료 시작 뒤 한 번 비우고 새로 쓴 입력은 이전 입력과 앞부분이 같아도 남긴다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    c.chat.setChatDraft('부산 동래구 전입 이전 질문')
    await ending(a, c, async () => {
      c.chat.setChatDraft('')
      c.chat.setChatDraft('부산 동래구 쓰레기 새 질문')
    })
    assert.equal(c.chat.getChatState().draft, '부산 동래구 쓰레기 새 질문')
  })

  test('ending이 여러 번 와도 처음 기준을 쓰고, 같은 시각의 변경도 상태로 판단한다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    await ending(a, c, async () => {
      c.chat.setChatDraft('ending 뒤 새 초안')
      deliver(channels.find((ch) => ch.handlers.length), { type: 'ending' })
    })
    assert.equal(c.chat.getChatState().draft, 'ending 뒤 새 초안')
  })

  test('종료 시작 뒤 등록을 해제했다가 새로 등록한 부분(홈 입력창: 비운 뒤 새로 씀)은 이전 등록 때문에 지워지지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    // 홈 입력창처럼 글자가 있을 때만 등록하고, 지우면 해제하며, 같은 화면 상태를 지우는 부분
    let text = '종료 전 홈 초안'
    const part = () => ({ hasData: () => true, expire: () => { text = '' } })
    let unregister = c.session.registerSessionPart(part())
    await ending(a, c, async () => {
      unregister() // 비움
      text = '비운 뒤 새 홈 초안'
      unregister = c.session.registerSessionPart(part()) // 새로 씀
    })
    assert.equal(text, '비운 뒤 새 홈 초안')
    unregister()
  })

  test('종료 시작 때 있던 부분을 비우지 않고 고쳤으면(등록 유지) 지운다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    let text = '종료 전 홈 초안'
    const unregister = c.session.registerSessionPart({ hasData: () => true, expire: () => { text = '' } })
    await ending(a, c, async () => { text = '종료 전 홈 초안 고침' })
    assert.equal(text, '')
    unregister()
  })

  test('종료가 실패하면 ending 뒤에도 아무것도 지우지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    const c = await openTab()
    c.chat.setChatDraft('남아야 하는 초안')
    backend.override = (method, path) => (method === 'DELETE' && path === SESSION ? { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } } : null)
    assert.equal(await a.conditions.endSession(), false)
    await settle()
    assert.equal(c.chat.getChatState().draft, '남아야 하는 초안')
  })
})

describe('C6(3차): 서버 세션 저장소가 가득 차 새 세션을 거부할 때', () => {
  const FULL = { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } }

  test('저장 실패를 알리고 입력한 초안·다른 탭의 저장 값을 지우지 않으며, 자리가 나면 다시 저장된다', async () => {
    const other = await openTab()
    await saveIn(other, { ...DRAFT, workLocation: '연산동' }) // 이미 데이터가 있는 다른 세션(이 탭과 다른 브라우저라고 본다)
    const otherCookies = [...backend.jar]
    backend.jar.clear() // 이 탭은 쿠키가 없는 새 사용자
    const tab = await openTab()
    backend.override = (method, path) => (method === 'POST' && path === SESSION ? FULL : null)
    tab.conditions.updateDraft(DRAFT)
    tab.conditions.saveConditions()
    await settle()
    const failed = tab.conditions.getConditionsState()
    assert.ok(failed.saveError !== null && failed.saving === false && failed.saved === null, '저장됨으로 표시하지 않고 실패를 알린다')
    assert.equal(failed.draft.workLocation, DRAFT.workLocation, '입력한 초안은 남는다')
    assert.equal(backend.jar.size, 0, '새 세션 쿠키가 생기지 않는다')
    assert.ok(otherCookies.length === 1 && backend.sessions.get(otherCookies[0])?.conditions?.workLocation === '연산동', '기존 세션의 생활 조건은 서버에 남는다')
    backend.override = null
    assert.deepEqual(tab.conditions.saveConditions(), { ok: true, changed: true })
    await settle()
    assert.equal(tab.conditions.getConditionsState().saved?.workLocation, DRAFT.workLocation, '자리가 나면 정상 저장')
  })

  test('상담 시작 때 세션을 열지 못하면 질문을 지우지 않고 오류로 남긴다', async () => {
    const tab = await openTab()
    backend.override = (method, path) => (method === 'POST' && path === SESSION ? FULL : null)
    tab.chat.askChat('합성 상담 질문')
    await settle()
    const turns = tab.chat.getChatState().turns
    assert.deepEqual(turns.map((t) => [t.query, t.status]), [['합성 상담 질문', 'error']], '질문은 남고 실패로 표시된다')
    assert.ok(!messages.some((m) => m?.type === 'ended' || m?.type === 'ending'), '다른 탭에 종료를 알리지 않는다')
  })
})

// 2026-11-29 Chrome E2E 결함 수정: 다른 탭이 종료한 뒤·서버가 세대를 초기화한 뒤에도 새 입력을 저장할 수 있게 새 세대를 받는다.
// 받은 탭은 종료 전 데이터를 먼저 지운 뒤에만 새 세대를 쓴다(서버의 세대 확인은 그대로).
describe('초기화 뒤 세대 회복(E2E 결함 수정)', () => {
  test('다른 탭의 종료 알림에 실린 새 세대는 이 탭의 종료 전 데이터를 지운 뒤에 쓰고, 형식이 다른 값은 쓰지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    a.chat.setChatDraft('종료 전 초안')
    const next = 'a1'.repeat(16)
    deliver(channels[0], { type: 'ended', sessions: [backend.cookie], generation: next })
    await settle()
    assert.ok(isEmptyTab(a))
    assert.equal(a.chat.getChatState().draft, '')
    assert.equal(a.session.currentGeneration(), next)
    deliver(channels[0], { type: 'ended', sessions: [], generation: 'not-a-generation' })
    await settle()
    assert.equal(a.session.currentGeneration(), next)
  })

  test('서버가 이 탭의 세대를 초기화하면(reset) 데이터를 지우고 새 세대 확인을 한 번만 한다', async () => {
    const a = await openTab()
    await saveIn(a)
    let checks = 0
    let finish
    a.session.registerGenerationCheck(() => { checks += 1; return new Promise((done) => { finish = done }) })
    const mark = a.session.sessionMark()
    a.session.noteGeneration(mark, '', true)
    a.session.noteGeneration(a.session.sessionMark(), '', true) // 확인 중에 또 와도 한 번만
    await settle()
    assert.ok(isEmptyTab(a))
    assert.equal(a.session.currentGeneration(), 'none')
    assert.equal(checks, 1)
    let settled = false
    void a.session.generationSettled().then(() => { settled = true })
    await settle()
    assert.equal(settled, false, '세션 시작은 확인이 끝날 때까지 기다린다')
    finish()
    await settle()
    assert.equal(settled, true)
  })
})
