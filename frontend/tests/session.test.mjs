// 세션 만료·종료·늦은 응답 회귀 테스트(FR-005·006, NFR-003). 실행: npm test
// - 새 의존성 없이 Vite의 SSR 로더로 실제 소스를 불러오고 Node 내장 테스트 러너로 실행한다(실제 API 모드).
// - 서버는 API_CONTRACT의 세션 계약을 흉내 낸 가짜 fetch이며, 응답이 도착하는 시점을 테스트가 직접 정한다.
// - 탭마다 모듈을 새로 불러와 메모리를 나누고, 쿠키와 BroadcastChannel만 공유한다. 모든 값은 합성 데이터다.
import assert from 'node:assert/strict'
import { after, afterEach, before, beforeEach, describe, test } from 'node:test'
import { createServer } from 'vite'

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
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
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
    const token = `t${++this.seq}`
    this.sessions.set(token, { conditions, at: this.time(), created: this.seq, saved: conditions ? ++this.saves : 0 })
    return token
  }
  open(conditions) {
    const token = this.create(conditions)
    this.jar.add(token)
    return token
  }

  process(method, path, body, tokens) {
    const json = (status, value) => ({ status, body: JSON.stringify(value) })
    const custom = this.override?.(method, path)
    if (custom) return json(custom.status, custom.body)
    for (const token of tokens) {
      if (this.sessions.has(token) && this.time() - this.sessions.get(token).at >= 30 * MIN) {
        this.sessions.delete(token)
        this.expired.add(token)
      }
    }
    const token = this.live(tokens)
    const session = this.sessions.get(token)
    if (session) session.at = this.time()
    const drop = tokens.filter((t) => !this.sessions.has(t))
    if (path === SESSION && method === 'POST') return session ? { status: 204, drop } : { status: 204, drop, add: this.create() }
    if (path === CONDITIONS && method === 'GET') {
      if (!session && tokens.some((t) => this.expired.has(t))) return { ...json(401, EXPIRED), drop }
      return { ...json(200, { conditions: session?.conditions ?? null }), drop }
    }
    if (path === CONDITIONS && method === 'PUT') {
      if (!session) return { ...json(401, EXPIRED), drop }
      session.conditions = body
      session.saved = ++this.saves
      return { status: 204, drop }
    }
    if (path === CONDITIONS && method === 'DELETE') {
      for (const t of tokens) if (this.sessions.has(t)) this.sessions.get(t).conditions = null
      return { status: 204, drop }
    }
    if (path === SESSION && method === 'DELETE') {
      for (const t of tokens) {
        this.sessions.delete(t)
        this.expired.delete(t)
      }
      return { status: 204, drop: tokens }
    }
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
    let result
    if (hold?.stage === 'request') {
      const delivered = hold.gate.then(() => { result = this.process(method, path, body, tokens) })
      await wait()
      await delivered
    } else {
      result = this.process(method, path, body, tokens)
      if (hold) await wait()
    }
    for (const t of result.drop ?? []) this.jar.delete(t)
    if (result.add) this.jar.add(result.add)
    return new Response(result.status === 204 ? null : result.body, { status: result.status, headers: { 'Content-Type': 'application/json' } })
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
    // 탭의 만료는 다른 탭에 알리지 않는다.
    assert.deepEqual(messages, [])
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

  test('명시적 세션 종료는 다른 탭에 즉시 반영되고, 단계와 시각 외에는 공유하지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    const b = await openTab()
    b.conditions.ensureConditionsRestored()
    b.chat.setChatDraft('합성 상담 초안')
    await settle()
    assert.equal(b.conditions.getConditionsState().saved.workLocation, '서면역')

    const hold = backend.hold('DELETE', SESSION)
    const ended = a.conditions.endSession()
    assert.ok(isEmptyTab(a), '종료한 탭은 즉시 비운다')
    assert.ok(isEmptyTab(b), '다른 탭도 즉시 비운다')
    assert.equal(b.chat.getChatState().draft, '')
    await hold.arrived
    assert.deepEqual(messages, [{ stage: 'ending', at: now }])
    hold.release()
    assert.equal(await ended, true)
    await settle()
    assert.equal(backend.sessions.size, 0)
    assert.deepEqual(messages, [{ stage: 'ending', at: now }, { stage: 'ended', at: now }])
    // 알림을 받은 탭이 다시 종료·알림을 보내지 않는다.
    assert.equal(backend.count('DELETE', SESSION), 1)
  })

  test('서버가 종료를 확인하지 못하면 실패로 알리고 종료 확인 알림을 보내지 않는다', async () => {
    const a = await openTab()
    await saveIn(a)
    backend.override = (method, path) => (method === 'DELETE' && path === SESSION ? { status: 503, body: { code: 'SERVICE_UNAVAILABLE', message: '', retryable: true } } : null)
    assert.equal(await a.conditions.endSession(), false)
    await settle()
    assert.ok(isEmptyTab(a))
    assert.deepEqual(messages.map((m) => m.stage), ['ending'])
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

  test('늦게 도착한 종료 알림은 그 뒤에 시작한 새 세션의 데이터를 지우지 않는다(B2)', async () => {
    const a = await openTab()
    const old = now
    now += 1000
    await saveIn(a)
    a.chat.setChatDraft('새 초안')
    deliver(channels[0], { stage: 'ending', at: old })
    deliver(channels[0], { stage: 'ended', at: old })
    await settle()
    assert.equal(a.conditions.getConditionsState().saved.workLocation, '서면역')
    assert.equal(a.chat.getChatState().draft, '새 초안')
    assert.equal(backend.serverConditions.workLocation, '서면역')
  })

  test('늦은 종료 알림은 종료 전 데이터만 지우고, 종료 뒤 저장한 조건은 남긴다', async () => {
    const a = await openTab()
    a.chat.setChatDraft('종료 전 초안')
    const old = now
    now += 1000
    await saveIn(a)
    deliver(channels[0], { stage: 'ended', at: old })
    await settle()
    assert.equal(a.chat.getChatState().draft, '')
    assert.equal(a.conditions.getConditionsState().saved.workLocation, '서면역')
  })

  test('종료가 확인됐을 때 서버에 없는 저장값은 화면에서도 지운다', async () => {
    const a = await openTab()
    const old = now
    now += 1000
    await saveIn(a)
    backend.sessions.clear() // 종료 요청보다 먼저 이전 세션에 저장된 값
    deliver(channels[0], { stage: 'ended', at: old })
    await settle()
    assert.ok(isEmptyTab(a))
  })

  test('형식이 다른 알림은 무시한다', async () => {
    const a = await openTab()
    await saveIn(a)
    for (const data of [null, 'session-ended', {}, { stage: 'ended' }, { stage: 'ended', at: 'x' }]) deliver(channels[0], data)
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
      () => deliver(channels.at(-1), { stage: 'ending', at: now }),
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
