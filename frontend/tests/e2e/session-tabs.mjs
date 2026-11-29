// 실제 Chrome(headless)·실제 FastAPI 백엔드로 확인하는 세션·다중 탭 회귀 테스트(FR-001·005·006, NFR-003·006).
// 실행: npm run test:e2e   (특정 묶음만: npm run test:e2e -- real|mixed|mock|expiry)
// - 새 의존성 없이 Chrome DevTools Protocol을 Node 내장 WebSocket으로 쓴다. Chrome 위치는 CHROME_PATH로 바꿀 수 있다.
// - Chrome과 FastAPI 사이에 네트워크 프록시를 두고 요청(서버 도착)과 응답(Set-Cookie 도착)의 순서를 결정적으로 제어한다.
// - 개발 서버(5173)·백엔드(8000)·DB와 겹치지 않게 별도 포트에 임시로 띄우고 끝나면 이 스크립트가 띄운 프로세스만 종료한다.
//   백엔드는 DB·ChromaDB 연결 없이 실행하고 backend/.env를 읽지 않는다. 모든 값은 합성 데이터다.
// - 실행 대상 소스를 바꾸려면 MOVEHOME_ROOT(저장소 사본 위치)를 지정한다(예: 수정 전 코드에서 재현).
// - 종료 코드: 모든 확인과 정리가 성공하면 0, 하나라도 실패하면 1.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import http from 'node:http'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = resolve(fileURLToPath(new URL('../../..', import.meta.url)))
const ROOT = resolve(process.env.MOVEHOME_ROOT ?? HERE)
const PYTHON = ['Scripts/python.exe', 'bin/python'].map((p) => join(HERE, 'backend/.venv', p)).find(existsSync)
const CHROME = process.env.CHROME_PATH ?? [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
].find(existsSync)
const only = process.argv[2]
const SESSION = '/api/session'
const CONDITIONS = '/api/session/conditions'
const DRAFT = { workLocation: '합성서면역', householdType: 'single', housingType: 'jeonse', jeonse: '10000', facilities: ['park'], district: '부산진구' }
const BODY = { workLocation: '합성늦은역', householdType: 'single', housingType: 'jeonse', budget: { depositMax: 10000, monthlyRentMax: null }, facilities: ['park'] }
const COMMAND_MS = 20_000
const CHECK_MS = 60_000
const temp = mkdtempSync(join(tmpdir(), 'movehome-e2e-'))
const children = []
const sleep = (ms) => new Promise((done) => setTimeout(done, ms))

/** 약속이 시간 안에 끝나지 않으면 실패시킨다(끝없이 기다리지 않게 한다). */
async function within(promise, ms, what) {
  let timer
  try {
    return await Promise.race([promise, new Promise((_, fail) => { timer = setTimeout(() => fail(new Error(`시간 초과: ${what}`)), ms) })])
  } finally {
    clearTimeout(timer)
  }
}

async function until(check, what, ms = 20_000) {
  const end = Date.now() + ms
  let last
  while (Date.now() < end) {
    try {
      last = await check()
      if (last) return last
    } catch (error) {
      last = error
    }
    await sleep(50)
  }
  throw new Error(`시간 초과: ${what}${last instanceof Error ? ` (${last.message})` : ''}`)
}

// ── 프로세스 ───────────────────────────────────────────────
function launch(command, args, options) {
  const child = spawn(command, args, { stdio: ['ignore', 'pipe', 'pipe'], ...options })
  child.text = ''
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (chunk) => { child.text += chunk })
  child.ended = new Promise((done) => child.once('close', done))
  children.push(child)
  return child
}

/** 자식이 띄운 프로세스(가상환경 python, Chrome 렌더러)까지 끝내고 종료를 확인한다. */
async function stop(child) {
  if (child.exitCode === null && child.signalCode === null) {
    if (process.platform === 'win32') spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' })
    else child.kill('SIGKILL')
  }
  await within(child.ended, 10_000, `프로세스 종료(${child.spawnfile.split(/[\\/]/).at(-1)})`)
}

/** 응답이 오면 본문을 읽고 연결을 닫는다(끝날 때 남는 연결이 없게 한다). */
function ping(url) {
  return new Promise((done, fail) => {
    const request = http.get(url, { agent: false, timeout: 2000 }, (response) => {
      response.resume()
      response.on('end', () => done(response.statusCode))
    })
    request.on('timeout', () => request.destroy(new Error('응답 없음')))
    request.on('error', fail)
  })
}
const up = (url) => until(async () => (await ping(url)) < 500, url, 40_000)

function startBackend(port, origins, idleMinutes = 30, { factory = 'app.main:create_app', extra = {} } = {}) {
  const env = { ...process.env, APP_ENV: 'test', LOG_LEVEL: 'DEBUG', CORS_ORIGINS: origins, SESSION_IDLE_MINUTES: String(idleMinutes), PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1', ...extra }
  for (const name of ['DATABASE_URL', 'CHROMA_HOST', 'CHROMA_PERSIST_DIR', 'GROQ_API_KEY']) delete env[name]
  // 작업 폴더에 .env가 없으므로 비밀 값을 읽지 않는다.
  return launch(PYTHON, ['-m', 'uvicorn', factory, '--factory', '--host', '127.0.0.1', '--port', String(port), '--workers', '1', '--app-dir', join(ROOT, 'backend')], { cwd: temp, env })
}

const caches = []
/** 서버마다 의존성 캐시를 나눈다. 같은 캐시를 함께 쓰면 동시에 준비하면서 화면이 다시 열려 검증에 섞인다. */
function startVite(port, env) {
  const cacheDir = join(HERE, 'frontend/node_modules', `.vite-e2e-${port}`)
  caches.push(cacheDir)
  const code = `
    const { createServer } = await import(${JSON.stringify(pathToFileURL(join(HERE, 'frontend/node_modules/vite/dist/node/index.js')).href)})
    const server = await createServer({ root: process.cwd(), cacheDir: ${JSON.stringify(cacheDir)}, logLevel: 'error',
      server: { port: ${port}, strictPort: true, host: 'localhost' }, optimizeDeps: { include: ['msw', 'msw/browser'] } })
    await server.listen()`
  return launch(process.execPath, ['--input-type=module', '-e', code], { cwd: join(ROOT, 'frontend'), env: { ...process.env, VITE_MOCK_DISABLE: '', ...env } })
}

// ── Chrome과 FastAPI 사이의 네트워크 프록시 ─────────────────
class Proxy {
  static async start(port, target) {
    const proxy = new Proxy()
    proxy.target = target
    proxy.holds = []
    proxy.log = []
    proxy.revokes = []
    proxy.stripRevoke = false
    proxy.server = http.createServer((req, res) => proxy.handle(req, res).catch(() => res.destroy()))
    await new Promise((done, fail) => {
      proxy.server.once('error', fail)
      proxy.server.listen(port, '127.0.0.1', done)
    })
    return proxy
  }

  /**
   * 다음 method+path 요청 하나를 붙잡는다.
   * stage 'request': 브라우저가 보냈지만 서버에는 아직 도착하지 않음 / 'response': 서버가 처리했지만 브라우저에는 아직 도착하지 않음
   * 'fail': 서버에 보내지 않고, release() 뒤 503 SERVICE_UNAVAILABLE로 답한다(서버 장애)
   * arrived: 붙잡힘, release(): 이어서 보냄, done: {status, setCookie} 브라우저까지 전달됨(또는 브라우저가 이미 취소함)
   */
  hold(method, path, stage) {
    const hold = { method, path, stage }
    hold.arrived = within(new Promise((done) => { hold.arrive = done }), COMMAND_MS, `${method} ${path} 붙잡기`)
    hold.arrived.catch(() => {})
    hold.gate = new Promise((done) => { hold.release = done })
    hold.done = new Promise((done) => { hold.finish = done })
    this.holds.push(hold)
    return hold
  }

  async handle(req, res) {
    const path = new URL(req.url, 'http://proxy').pathname
    const chunks = []
    for await (const chunk of req) chunks.push(chunk)
    this.log.push(`${req.method} ${path}`)
    if (req.headers['x-movehome-start-revoke']) this.revokes.push(`${req.method} ${path}`)
    if (this.stripRevoke) {
      // 대조군(수정 전 동작): 세션 시작 무효화(C2 4차)를 서버에 전하지 않는다.
      delete req.headers['x-movehome-start-revoke']
      if (req.method === 'DELETE' && path === '/api/session/starts') {
        const cors = req.headers.origin ? { 'access-control-allow-origin': req.headers.origin, 'access-control-allow-credentials': 'true', vary: 'Origin' } : {}
        res.writeHead(204, cors)
        res.end()
        return
      }
    }
    const hold = this.holds.find((h) => h.method === req.method && h.path === path)
    if (hold) this.holds.splice(this.holds.indexOf(hold), 1)
    if (hold?.stage === 'request') {
      hold.arrive()
      await hold.gate
    }
    if (hold?.stage === 'fail') {
      hold.arrive()
      await hold.gate
      if (!res.destroyed) {
        const cors = req.headers.origin ? { 'access-control-allow-origin': req.headers.origin, 'access-control-allow-credentials': 'true', vary: 'Origin' } : {}
        res.writeHead(503, { 'content-type': 'application/json', ...cors })
        res.end(JSON.stringify({ code: 'SERVICE_UNAVAILABLE', message: '', retryable: true }))
      }
      hold.finish({ status: 503, setCookie: [], canceled: res.destroyed })
      return
    }
    // 브라우저가 그 사이 취소했더라도 이미 네트워크에 나간 요청은 서버에 도착한다.
    const answer = await this.forward(req, Buffer.concat(chunks))
    if (hold?.stage === 'response') {
      hold.arrive(answer.status)
      await hold.gate
    }
    if (!res.destroyed) {
      res.writeHead(answer.status, answer.headers)
      res.end(answer.body)
    }
    hold?.finish({ status: answer.status, setCookie: answer.headers['set-cookie'] ?? [], canceled: res.destroyed })
  }

  forward(req, body) {
    return new Promise((done, fail) => {
      const out = http.request({ host: '127.0.0.1', port: this.target, method: req.method, path: req.url, agent: false, headers: { ...req.headers, connection: 'close' } }, (response) => {
        const chunks = []
        response.on('data', (chunk) => chunks.push(chunk))
        response.on('end', () => {
          const headers = { ...response.headers }
          delete headers.connection
          delete headers['transfer-encoding']
          done({ status: response.statusCode, headers, body: Buffer.concat(chunks) })
        })
      })
      out.on('error', fail)
      out.end(body)
    })
  }

  async stop() {
    this.holds.length = 0
    this.server.closeAllConnections()
    await new Promise((done) => this.server.close(done))
  }
}

// ── Chrome DevTools Protocol ───────────────────────────────
class Cdp {
  static async connect(url) {
    const cdp = new Cdp()
    cdp.ws = new WebSocket(url)
    cdp.id = 0
    cdp.waiting = new Map()
    cdp.listeners = new Set()
    cdp.closed = new Promise((done) => cdp.ws.addEventListener('close', done, { once: true }))
    cdp.ws.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data)
      if (message.id) {
        const entry = cdp.waiting.get(message.id)
        cdp.waiting.delete(message.id)
        if (message.error) entry?.fail(new Error(message.error.message))
        else entry?.done(message.result)
      } else cdp.listeners.forEach((listener) => listener(message))
    })
    cdp.closed.then(() => {
      for (const { fail } of cdp.waiting.values()) fail(new Error('Chrome 연결이 끊어짐'))
      cdp.waiting.clear()
    })
    await within(new Promise((done, fail) => {
      cdp.ws.addEventListener('open', done, { once: true })
      cdp.ws.addEventListener('error', fail, { once: true })
    }), COMMAND_MS, 'Chrome 연결')
    return cdp
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id
    const reply = new Promise((done, fail) => this.waiting.set(id, { done, fail }))
    this.ws.send(JSON.stringify({ id, method, params, sessionId }))
    return within(reply, COMMAND_MS, method)
  }
  /** Chrome을 정상 종료하고 연결이 닫힐 때까지 기다린다. */
  async close() {
    if (this.ws.readyState === WebSocket.OPEN) {
      const id = ++this.id
      this.ws.send(JSON.stringify({ id, method: 'Browser.close' }))
    }
    await within(this.closed, 10_000, 'Chrome 종료')
  }
}

let browser

class Tab {
  static async open(context, url, { noLocks = false, noChannel = false } = {}) {
    const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank', browserContextId: context })
    const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true })
    const tab = new Tab()
    Object.assign(tab, { targetId, sessionId, requests: [], errors: [], console: [] })
    tab.listener = ({ method, params, sessionId: from }) => {
      if (from !== sessionId) return
      if (method === 'Network.requestWillBeSent') tab.requests.push(`${params.request.method} ${new URL(params.request.url).pathname}`)
      if (method === 'Runtime.exceptionThrown') tab.errors.push(params.exceptionDetails.exception?.description ?? params.exceptionDetails.text)
      if (method === 'Runtime.consoleAPICalled') tab.console.push(JSON.stringify(params.args.map((a) => a.value ?? a.description)))
    }
    browser.listeners.add(tab.listener)
    for (const domain of ['Page', 'Runtime', 'Network']) await tab.send(`${domain}.enable`)
    // Web Locks가 없는 브라우저를 흉내 낸다(앱 코드보다 먼저 실행).
    if (noLocks) await tab.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { Object.defineProperty(Navigator.prototype, 'locks', { get() { return undefined } }) } catch (e) {}" })
    // BroadcastChannel이 없는 브라우저를 흉내 낸다(탭 사이 알림이 전혀 오지 않음, C2 5차).
    if (noChannel) await tab.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { Object.defineProperty(window, 'BroadcastChannel', { value: undefined, configurable: true }) } catch (e) {}" })
    if (url) await tab.go(url)
    return tab
  }
  send(method, params) { return browser.send(method, params, this.sessionId) }
  async eval(expression) {
    const { result, exceptionDetails } = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true })
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text)
    return result.value
  }
  async go(url) {
    await this.send('Page.navigate', { url })
    await until(() => this.eval(`location.href === ${JSON.stringify(url)} && document.readyState === 'complete' && document.querySelector('h1') !== null`), url)
  }
  /** 화면 컴포넌트와 같은 모듈 인스턴스를 부른다. */
  lib(name, body, dir = 'lib') { return this.eval(`import('/src/${dir}/${name}.ts').then((m) => (${body})(m))`) }
  state() {
    return this.lib('conditions-store', `(m) => { const s = m.getConditionsState(); return { saved: s.saved?.workLocation ?? null, draft: s.draft.workLocation, notice: s.notice, restore: s.restore, saving: s.saving, error: s.saveError?.code ?? null } }`)
  }
  turns() { return this.lib('chat-store', '(m) => m.getChatState().turns.map((t) => ({ query: t.query, status: t.status, retryable: m.isRetryableTurn(t) }))') }
  startSave(draft = DRAFT) { return this.lib('conditions-store', `(m) => { m.updateDraft(${JSON.stringify(draft)}); return m.saveConditions().ok }`) }
  async save(draft = DRAFT) {
    await this.startSave(draft)
    await until(async () => (await this.state()).saved === draft.workLocation, '저장')
  }
  /** 종료를 시작만 하고 기다리지 않는다. 결과는 window.__ended에 남긴다. */
  startEnd() { return this.lib('conditions-store', '(m) => { window.__ended = null; m.endSession().then((ok) => { window.__ended = ok }) }') }
  ended() { return until(async () => (await this.eval('window.__ended')) === true, '세션 종료 확인') }
  text() { return this.eval('document.body.innerText + [...document.querySelectorAll("input, textarea")].map((e) => e.value).join("|")') }
  value(selector) { return this.eval(`document.querySelector(${JSON.stringify(selector)})?.value ?? null`) }
  /** 실제 키보드 입력 */
  async type(selector, text) {
    await until(() => this.eval(`Boolean(document.querySelector(${JSON.stringify(selector)} + ':enabled'))`), selector)
    await this.eval(`document.querySelector(${JSON.stringify(selector)}).focus()`)
    await this.send('Input.insertText', { text })
    await until(async () => (await this.value(selector)) === text, `입력 ${selector}`)
  }
  /** 지금 내용을 전체 선택한 뒤 실제 입력으로 바꾼다(한 번도 비우지 않고 고침) */
  async replace(selector, text) {
    await this.eval(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); el.focus(); el.select() })()`)
    await this.send('Input.insertText', { text })
    await until(async () => (await this.value(selector)) === text, `고침 ${selector}`)
  }
  async press(key) {
    for (const type of ['keyDown', 'keyUp']) await this.send('Input.dispatchKeyEvent', { type, key, code: key, windowsVirtualKeyCode: 13, text: type === 'keyDown' ? '\r' : undefined })
  }
  async link(href) {
    await this.eval(`document.querySelector('a[href="${href}"]').click()`)
    await until(() => this.eval(`location.pathname === '${href}'`), href)
  }
  /** 이 탭의 시계만 앞당기고, 타이머가 늦은 탭으로 돌아온 것처럼 만료를 확인시킨다. */
  shift(minutes) {
    return this.eval(`(() => { const real = Date.now.bind(Date); Date.now = () => real() + ${minutes} * 60000; document.dispatchEvent(new Event('visibilitychange')) })()`)
  }
  api(method, base, path, body, headers = {}) {
    const all = { ...(body ? { 'Content-Type': 'application/json' } : {}), ...headers }
    return this.eval(`fetch(${JSON.stringify(base + path)}, { method: ${JSON.stringify(method)}, credentials: 'include', cache: 'no-store', headers: ${JSON.stringify(all)}${body ? `, body: ${JSON.stringify(JSON.stringify(body))}` : ''} }).then(async (r) => ({ status: r.status, body: await r.text() }))`)
  }
  /** 앱이 세션 경로 요청에 싣는 머리글(이 탭의 초기화 세대·묶인 세션, 8d23345 C2). 앱과 같은 사용자 흐름으로 직접 요청할 때 쓴다. */
  async appHeaders() {
    const [generation, session] = await Promise.all([this.lib('session', '(m) => m.currentGeneration()'), this.lib('session', '(m) => m.currentSession()')])
    return { ...(generation ? { 'X-MoveHome-Generation': generation } : {}), ...(session ? { 'X-MoveHome-Session': session } : {}) }
  }
  /** 앱을 거치지 않은 요청을 시작만 한다. 결과는 rawResult()로 읽는다. */
  startRaw(method, base, path, body) {
    return this.eval(`void fetch(${JSON.stringify(base + path)}, { method: ${JSON.stringify(method)}, credentials: 'include', cache: 'no-store'${body ? `, headers: { 'Content-Type': 'application/json' }, body: ${JSON.stringify(JSON.stringify(body))}` : ''} }).then(async (r) => { window.__raw = { status: r.status, body: await r.text() } })`)
  }
  rawResult() { return until(() => this.eval('window.__raw ?? null'), '직접 보낸 요청의 결과') }
  async serverWork(base) {
    const { status, body } = await this.api('GET', base, CONDITIONS)
    return status === 200 ? (JSON.parse(body).conditions?.workLocation ?? null) : status
  }
  storage() { return this.eval('JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, document.cookie])') }
  /** 브라우저 쿠키 저장소에 실제로 남은 세션 쿠키 */
  async cookies() { return (await this.send('Network.getAllCookies')).cookies.filter((c) => c.name.startsWith('mh_sid')) }
}

const newContext = async () => (await browser.send('Target.createBrowserContext')).browserContextId
const closeContext = (context) => browser.send('Target.disposeBrowserContext', { browserContextId: context }).catch(() => {})

// ── 테스트 실행 ────────────────────────────────────────────
const results = []
async function record(group, name, run) {
  try {
    await within(run(), CHECK_MS, '확인 전체')
    results.push(true)
    console.log(`✔ [${group}] ${name}`)
  } catch (error) {
    results.push(false)
    console.log(`✖ [${group}] ${name}\n    ${String(error.message).split('\n').slice(0, 8).join('\n    ')}`)
  } finally {
    for (const proxy of proxies) {
      proxy.holds.splice(0).forEach((hold) => hold.release())
    }
  }
}

// 최소 구성 실행(메모리 부족 장비): 그룹을 쉼표로 여럿 고를 수 있고(E2E 그룹 인자), E2E_MATCH(정규식)로 이름을 더 좁힌다.
const groups = only ? only.split(',') : null
const match = process.env.E2E_MATCH ? new RegExp(process.env.E2E_MATCH) : null

async function check(group, name, run, context) {
  if (groups && !groups.includes(group)) return
  if (match && !match.test(name)) return
  const own = context ?? await newContext()
  const tabs = []
  const open = async (url, options) => { const tab = await Tab.open(own, url, options); tabs.push(tab); return tab }
  await record(group, name, async () => {
    await run(open)
    for (const tab of tabs) {
      assert.deepEqual(tab.errors, [], '화면 예외 없음')
      assert.ok(!tab.console.join().includes('합성'), '콘솔에 입력 값 없음')
    }
  })
  tabs.forEach((tab) => browser.listeners.delete(tab.listener))
  await closeContext(own)
}

const API = 'http://localhost:8010'
const API_SHORT = 'http://localhost:8011'
const REAL = 'http://localhost:5190'
const MIXED = 'http://localhost:5191'
const MOCK = 'http://localhost:5192'
const SHORT = 'http://localhost:5193'
const MIXED_SHORT = 'http://localhost:5194'
const AI = 'http://localhost:5195' // 실제 백엔드 + 느린 가짜 AI(tests/e2e_app.py)
const API_AI = 'http://localhost:8014'
let proxies = []
let proxy
let proxyShort
let backend

const assertCleared = async (tab, what) => {
  const state = await tab.state()
  assert.deepEqual([state.saved, state.draft], [null, ''], what)
  assert.ok(!(await tab.text()).includes('합성'), `${what}: 화면에 남은 입력 값 없음`)
}

async function sharedSessionChecks(group, origin) {
  await check(group, '비활성 탭의 만료가 활성 탭의 서버 세션·화면을 유지한다', async (open) => {
    const a = await open(`${origin}/conditions`)
    await a.save()
    const b = await open(`${origin}/conditions`)
    await until(async () => (await b.state()).notice === 'restored', '두 번째 탭 복원')
    assert.equal(await b.value('#cond-workLocation'), DRAFT.workLocation)
    b.requests.length = 0
    await b.shift(31)
    await until(async () => (await b.state()).saved === null, '탭 만료')
    assert.equal(await a.serverWork(API), DRAFT.workLocation)
    assert.ok(!b.requests.includes('DELETE /api/session'), '서버 세션 종료를 요청하지 않음')
    assert.equal(await a.value('#cond-workLocation'), DRAFT.workLocation)
    await assertCleared(b, '만료된 탭')
    assert.ok((await b.text()).includes('30분 동안 사용하지 않아'))
    // 활성 탭은 계속 같은 세션에 저장하고, 새로고침해도 복원한다.
    await a.save({ ...DRAFT, workLocation: '합성동래역' })
    await a.go(`${origin}/benefits`)
    await until(async () => (await a.state()).saved === '합성동래역', '새로고침 복원')
  })
  await check(group, '명시적 세션 종료가 다른 탭(조건·상담 초안·홈 초안)에 반영된다', async (open) => {
    const a = await open(`${origin}/conditions`)
    await a.save()
    const b = await open(`${origin}/chat`)
    await until(async () => (await b.state()).saved !== null, '복원')
    await b.type('textarea', '합성 상담 초안')
    const c = await open(`${origin}/`)
    await c.type('textarea', '합성 홈 초안')
    const other = await newContext()
    const stranger = await Tab.open(other, `${origin}/conditions`)
    await stranger.save({ ...DRAFT, workLocation: '합성다른역' })
    await a.startEnd()
    await a.ended()
    await until(async () => (await c.value('textarea')) === '' && (await b.value('textarea')) === '', '다른 탭 초안 삭제')
    for (const [tab, what] of [[a, '종료한 탭'], [b, '상담 탭'], [c, '홈 탭']]) await assertCleared(tab, what)
    assert.equal(await a.serverWork(API), null)
    assert.deepEqual(await a.cookies(), [])
    // 다른 브라우저(쿠키가 다른 세션)에는 영향이 없다.
    assert.equal(await stranger.serverWork(API), '합성다른역')
    await closeContext(other)
    // 종료 뒤의 새 활동은 새 세션을 만든다.
    await b.save({ ...DRAFT, workLocation: '합성새역' })
    assert.equal(await b.serverWork(API), '합성새역')
  })
}

async function realChecks() {
  await sharedSessionChecks('real', REAL)

  // ── B1: 종료 전에 보낸 요청이 종료 뒤 서버에 도착 ──
  await check('real', 'B1 종료 전에 보낸 PUT이 종료 뒤 서버에 도착해도 조건을 되살리지 않는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/conditions`)
    await until(async () => (await b.state()).saved !== null, '복원')
    const put = proxy.hold('PUT', CONDITIONS, 'request')
    await b.startSave({ ...DRAFT, workLocation: '합성늦은역' })
    await put.arrived
    await a.startEnd()
    await a.ended()
    assert.equal(await a.serverWork(API), null)
    put.release()
    const result = await put.done
    assert.equal(result.status, 401)
    assert.ok(!result.setCookie.some((c) => !/Max-Age=0/i.test(c)), '새 쿠키를 주지 않음')
    await until(async () => !(await b.state()).saving, '저장 정리')
    await assertCleared(b, '저장하던 탭')
    assert.equal(await a.serverWork(API), null)
    assert.equal(await b.serverWork(API), null)
    assert.deepEqual(await a.cookies(), [])
  })
  await check('real', 'B1 종료 뒤 새 세션을 시작했어도 이전 PUT은 새 세션에 쓰지 못한다(앱을 거치지 않은 요청 포함)', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/`)
    const put = proxy.hold('PUT', CONDITIONS, 'request')
    await b.startRaw('PUT', API, CONDITIONS, BODY)
    await put.arrived
    await a.startEnd()
    await a.ended()
    const c = await open(`${REAL}/conditions`)
    await c.save({ ...DRAFT, workLocation: '합성새역' })
    put.release()
    assert.equal((await b.rawResult()).status, 401)
    assert.equal(await c.serverWork(API), '합성새역')
    assert.equal((await c.cookies()).length, 1)
  })
  // C2(2026-11-27)로 바뀐 점: 세션 시작과 종료는 브라우저 안에서 한 번에 하나씩(Web Locks) 한다.
  // 그래서 시작 요청이 멈춰 있는 동안에는 종료를 보내지 않고 기다린다(이전에는 종료가 먼저 끝난 뒤 늦은 시작이 도착할 수 있었다).
  await check('real', 'B1·C2 멈춘 세션 시작이 끝날 때까지 종료를 보내지 않고, 끝난 뒤의 새 세션에 이전 조건이 섞이지 않는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/conditions`)
    await until(async () => (await b.state()).saved !== null, '복원')
    const post = proxy.hold('POST', SESSION, 'request')
    await b.startSave({ ...DRAFT, workLocation: '합성늦은역' })
    await post.arrived
    const deletes = proxy.log.filter((l) => l === `DELETE ${SESSION}`).length
    await a.startEnd()
    await sleep(500)
    assert.equal(proxy.log.filter((l) => l === `DELETE ${SESSION}`).length, deletes, '시작 요청이 끝나기 전에는 종료를 보내지 않는다')
    post.release()
    assert.equal((await post.done).status, 204)
    await a.ended()
    await until(async () => !(await b.state()).saving, '저장 정리')
    assert.equal(await a.serverWork(API), null, '종료 뒤 서버에 조건이 남지 않는다')
    const c = await open(`${REAL}/conditions`)
    await c.save({ ...DRAFT, workLocation: '합성새역' })
    assert.equal(await c.serverWork(API), '합성새역')
    assert.notEqual((await b.state()).saved, '합성늦은역', '이전 탭이 이전 조건을 되살리지 않는다')
    await c.save({ ...DRAFT, workLocation: '합성다음역' })
    assert.equal(await c.serverWork(API), '합성다음역')
    assert.equal((await c.cookies()).length, 1)
  })

  // ── B2: 이전 응답의 Set-Cookie가 새 세션 뒤에 도착 ──
  // C2·C5(2026-11-27)로 바뀐 점: 종료 응답이 오기 전에는 같은 브라우저에서 새 세션을 시작하지 않는다(시작이 기다린다).
  // 종료 응답이 늦어도, 그 뒤 시작한 새 세션의 쿠키·조건·화면은 그대로다.
  await check('real', 'B2·C2 늦은 DELETE 응답 뒤에 시작한 새 세션의 쿠키·조건·화면이 그대로다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const [old] = await a.cookies()
    const c = await open(`${REAL}/`)
    const end = proxy.hold('DELETE', SESSION, 'response')
    await a.startEnd()
    assert.equal(await end.arrived, 204)
    await c.startSave({ ...DRAFT, workLocation: '합성새역' })
    await sleep(500)
    assert.equal(proxy.log.filter((l) => l === `PUT ${CONDITIONS}`).length > 0 && (await c.state()).saved === '합성새역', false, '종료가 끝나기 전에는 새 세션에 저장하지 않는다')
    end.release()
    const { setCookie, canceled } = await end.done
    assert.equal(canceled, false, '응답이 실제로 브라우저에 도착함')
    assert.ok(setCookie.some((k) => k.startsWith(`${old.name}=`) && /Max-Age=0/i.test(k)), '이전 쿠키 삭제가 실제로 실려 있음')
    await a.ended()
    // C2(8d23345): 종료 중인 세션에 묶인 탭이 종료와 겹쳐 보낸 저장은 새 세션으로 옮기지 않고 버린다(세션 만료 안내).
    await until(async () => (await c.state()).saving === false, '겹친 저장 정리')
    assert.notEqual((await c.state()).saved, '합성새역', '초기화와 겹친 저장은 반영하지 않는다')
    assert.equal(await a.serverWork(API), null, '서버에 겹친 저장이 없다')
    // 종료가 끝난 뒤의 새 활동은 새 세션에 저장된다(늦은 DELETE 응답이 새 세션을 건드리지 않는지 아래에서 확인).
    await c.save({ ...DRAFT, workLocation: '합성새역' })
    await until(async () => (await c.cookies()).every((k) => k.name !== old.name), '이전 쿠키 삭제 적용')
    assert.equal((await c.cookies()).length, 1)
    assert.equal(await c.serverWork(API), '합성새역')
    await sleep(500) // 늦은 알림이 화면을 지우는지 볼 시간
    assert.equal((await c.state()).saved, '합성새역')
    await c.go(`${REAL}/conditions`)
    await until(async () => (await c.state()).saved === '합성새역', '새로고침 복원')
  })
  await check('real', 'B2·C2 늦은 세션 시작 응답(Set-Cookie)이 끝난 뒤에야 종료하고, 그 뒤의 새 세션은 하나다', async (open) => {
    const b = await open(`${REAL}/conditions`)
    const post = proxy.hold('POST', SESSION, 'response')
    await b.startSave({ ...DRAFT, workLocation: '합성늦은역' })
    await post.arrived
    const a = await open(`${REAL}/`)
    await a.startEnd() // 다른 탭의 종료: 시작 응답이 끝날 때까지 기다린다.
    post.release()
    const { setCookie, canceled } = await post.done
    assert.ok(!canceled && setCookie.length > 0, '늦은 Set-Cookie가 실제로 도착함')
    await a.ended()
    await until(async () => !(await b.state()).saving, '저장 정리')
    assert.equal((await a.cookies()).length, 0, '종료가 늦게 받은 쿠키까지 지운다(살아남는 세션 없음)')
    const c = await open(`${REAL}/conditions`)
    await c.save({ ...DRAFT, workLocation: '합성새역' })
    assert.equal(await c.serverWork(API), '합성새역')
    assert.equal((await c.cookies()).length, 1)
    await c.go(`${REAL}/conditions`)
    await until(async () => (await c.state()).saved === '합성새역', '새로고침 복원')
  })
  await check('real', 'B2 늦은 저장·조회 응답이 새 세션의 쿠키를 바꾸지 않는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/`)
    // 홈도 입력을 열기 전에 세션을 확인한다(8d23345). 그 조회가 끝난 뒤에 직접 조회를 붙잡는다.
    await until(async () => ['done', 'error'].includes((await b.state()).restore), '홈 세션 확인')
    const get = proxy.hold('GET', CONDITIONS, 'request')
    await b.startRaw('GET', API, CONDITIONS)
    await get.arrived
    await a.startEnd()
    await a.ended()
    await a.save({ ...DRAFT, workLocation: '합성새역' })
    const before = (await a.cookies()).map((k) => [k.name, k.value])
    get.release()
    const late = await b.rawResult()
    // 종료된 세션 쿠키로 보낸 늦은 조회: 서버는 401(끝난 세대) 또는 빈 조건만 준다. 어느 쪽이든 새 세션의 값은 없다.
    assert.ok(late.status === 401 || JSON.parse(late.body).conditions === null, '종료된 세션의 조회는 비어 있음')
    assert.ok(!late.body.includes('합성'), '늦은 조회에 새 세션·이전 세션의 값이 없다')
    assert.deepEqual((await a.cookies()).map((k) => [k.name, k.value]), before)
    assert.equal(await a.serverWork(API), '합성새역')
  })

  // ── 기존 오류 회귀 ──
  await check('real', '탭 만료 뒤 도착한 복원 200 응답이 조건을 되살리지 않는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open()
    const get = proxy.hold('GET', CONDITIONS, 'response')
    await b.go(`${REAL}/chat`)
    assert.equal(await get.arrived, 200)
    // 첫 세션 확인(복원 응답)이 오기 전에는 입력이 잠겨 있다(8d23345: 초기화 전 데이터를 새 세대에 섞지 않음).
    await until(() => b.eval('document.querySelector("textarea")?.matches(":disabled") === true'), '확인 전 입력 잠김')
    await b.shift(31)
    get.release()
    await get.done
    await until(async () => (await b.state()).restore !== 'loading', '늦은 복원 처리')
    await assertCleared(b, '만료된 탭')
    await b.lib('session', '(m) => m.checkSession()')
    assert.equal((await b.state()).saved, null)
    assert.equal(await a.serverWork(API), DRAFT.workLocation)
  })
  await check('real', '초기화 뒤 도착한 복원 응답을 버린다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open()
    const get = proxy.hold('GET', CONDITIONS, 'response')
    await b.go(`${REAL}/conditions`)
    await get.arrived
    await b.lib('conditions-store', '(m) => m.resetConditions()')
    get.release()
    await get.done
    await until(async () => (await b.serverWork(API)) === null, '서버 조건 삭제')
    await assertCleared(b, '초기화한 탭')
  })
  await check('real', '홈 입력 초안도 30분 미사용 때 지운다', async (open) => {
    const a = await open(`${REAL}/`)
    await a.type('textarea', '합성 홈 초안')
    await a.shift(29)
    assert.equal(await a.value('textarea'), '합성 홈 초안')
    await a.shift(31)
    await until(async () => (await a.value('textarea')) === '', '홈 초안 삭제')
    // 개발 서버의 /src/api/… 소스 요청은 제외한다. 홈은 입력을 열기 전 세션 확인(조건 조회)만 하고 그 밖의 API는 부르지 않는다(8d23345).
    const calls = a.requests.filter((r) => r.split(' ')[1].startsWith('/api/') && !r.startsWith('OPTIONS '))
    assert.deepEqual(calls.filter((r) => r !== `GET ${CONDITIONS}`), [], '홈은 세션 확인 외 API를 호출하지 않음')
    await a.type('textarea', '합성 다시 입력')
  })
  await check('real', '저장·새로고침 복원·새 대화·초기화의 삭제 범위, 쿠키·저장소', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const found = await a.cookies()
    assert.equal(found.length, 1)
    const [cookie] = found
    assert.match(cookie.name, /^mh_sid_[0-9a-f]{16}$/)
    assert.deepEqual([cookie.httpOnly, cookie.sameSite, cookie.path, cookie.session], [true, 'Lax', '/api', true])
    const stored = await a.storage()
    assert.ok(!stored.includes('합성') && !stored.includes(cookie.value) && !stored.includes(cookie.name), '저장소·URL에 개인정보·토큰 없음')
    await a.go(`${REAL}/conditions`)
    await until(async () => (await a.value('#cond-workLocation')) === DRAFT.workLocation, '복원')
    await a.link('/chat')
    await a.type('textarea', '합성 상담 초안')
    await a.lib('chat-store', '(m) => m.resetChat()')
    await until(async () => (await a.value('textarea')) === '', '새 대화')
    assert.equal(await a.serverWork(API), DRAFT.workLocation)
    await a.type('textarea', '합성 상담 초안')
    await a.lib('conditions-store', '(m) => m.resetConditions()')
    await until(async () => (await a.serverWork(API)) === null, '서버 조건 삭제')
    assert.equal(await a.value('textarea'), '합성 상담 초안')
    assert.deepEqual((await a.cookies()).map((c) => c.value), [cookie.value], '조건 초기화는 세션을 유지')
  })
  await check('real', '저장 도중 다른 탭이 세션을 종료해도 거짓 저장됨이 없다(반복 경합)', async (open) => {
    const a = await open(`${REAL}/conditions`)
    const b = await open(`${REAL}/conditions`)
    for (let i = 0; i < 10; i++) {
      await a.save({ ...DRAFT, workLocation: `합성역${i}` })
      await Promise.all([b.startSave({ ...DRAFT, workLocation: `합성나역${i}` }), a.startEnd()])
      await a.ended()
      await until(async () => !(await b.state()).saving, '저장 종료')
      await until(async () => {
        const shown = (await b.state()).saved
        return shown === null || shown === await b.serverWork(API)
      }, '저장됨으로 보이면 서버에도 있어야 함', 3000)
      await b.startEnd()
      await b.ended()
    }
  })
  await check('real', 'C2 쿠키 없는 세 탭이 동시에 저장해도 서버 세션·쿠키는 하나다(실제 Web Locks)', async (open) => {
    const tabs = [await open(`${REAL}/conditions`), await open(`${REAL}/conditions`), await open(`${REAL}/conditions`)]
    const posts = proxy.log.filter((l) => l === `POST ${SESSION}`).length
    await Promise.all(tabs.map((tab, i) => tab.startSave({ ...DRAFT, workLocation: `합성동시${i}역` })))
    for (const tab of tabs) await until(async () => !(await tab.state()).saving, '저장 끝')
    assert.equal((await tabs[0].cookies()).length, 1, '세션 쿠키 하나')
    assert.ok(proxy.log.filter((l) => l === `POST ${SESSION}`).length - posts >= 3, '탭마다 시작을 확인했다(같은 세션을 받음)')
    assert.equal(await tabs[0].endSession?.() ?? true, true)
  })
  await check('real', 'B6 화면의 내 정보 모두 지우기: 서버·다른 탭·쿠키를 지운다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/conditions`)
    await until(async () => (await b.state()).saved !== null, '다른 탭 복원')
    await a.eval(`[...document.querySelectorAll('button')].find((el) => el.textContent.includes('내 정보 모두 지우기')).click()`)
    await until(async () => (await a.text()).includes('모두 지웠어요'), '완료 안내')
    await until(async () => (await b.state()).saved === null, '다른 탭도 비움')
    assert.equal((await a.cookies()).length, 0)
    assert.equal(await a.serverWork(API), null)
  })
  await check('real', 'C2 Web Locks 없이 세 탭이 지연된 세션 시작으로 동시에 저장해도 쿠키·세션이 하나로 모이고 마지막 조건이 남는다', async (open) => {
    const tabs = [await open(`${REAL}/conditions`, { noLocks: true }), await open(`${REAL}/conditions`, { noLocks: true }), await open(`${REAL}/conditions`, { noLocks: true })]
    assert.equal(await tabs[0].eval('navigator.locks === undefined'), true, 'Web Locks 비활성')
    const holds = tabs.map(() => proxy.hold('POST', SESSION, 'response'))
    await Promise.all(tabs.map((tab, i) => tab.startSave({ ...DRAFT, workLocation: `합성동시${i}역` })))
    await Promise.all(holds.map((h) => h.arrived))
    for (const h of [...holds].reverse()) { h.release(); await h.done } // 생성 응답 순서를 바꾼다
    for (const tab of tabs) await until(async () => !(await tab.state()).saving, '저장 끝')
    for (const [i, tab] of tabs.entries()) await tab.save({ ...DRAFT, workLocation: `합성병합${i}역` })
    assert.equal((await tabs[0].cookies()).length, 1, '중복 세션 쿠키가 하나로 모인다')
    assert.equal(await tabs[0].serverWork(API), '합성병합2역')
  })
  // 8d23345부터 홈도 입력 전에 세션을 확인해 같은 세션에 묶인다. 묶이지 않은 탭의 C7 규칙은 단위 시험(tests/session.test.mjs)이 확인한다.
  await check('real', 'C7 종료 중 홈 탭(세션에 묶임): 고친 이전 초안까지 모두 지우고 번호가 남지 않으며, 종료 뒤 새 입력은 남는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const [edit, clear, fresh] = [await open(`${REAL}/`), await open(`${REAL}/`), await open(`${REAL}/`)]
    for (const tab of [edit, clear, fresh]) await until(async () => (await tab.lib('session', '(m) => m.currentSession()')) !== null, '홈 탭 세션 확인')
    await edit.type('textarea', '합성 전화 010-0000-0000 이전 초안')
    await clear.type('textarea', '합성 이전 초안 둘')
    const del = proxy.hold('DELETE', SESSION, 'response')
    await a.startEnd()
    assert.equal(await del.arrived, 204) // 서버는 종료했고 응답만 멈춰 있다(ending 알림은 이미 갔다)
    await sleep(300)
    await edit.replace('textarea', '연락 010-0000-0000 고친 초안') // 앞뒤를 모두 고쳤지만 비운 적 없음 → 이전 입력
    await clear.replace('textarea', '')
    await clear.type('textarea', '합성 비운 뒤 새 초안')
    await fresh.type('textarea', '합성 종료 뒤 새 초안')
    del.release()
    await a.ended()
    // 묶인 탭은 종료된 세션의 데이터를 모두 지운다(종료와 겹쳐 쓴 입력 포함, 안전한 쪽).
    for (const tab of [edit, clear, fresh]) await until(async () => (await tab.value('textarea')) === '', '종료된 세션 탭 비움')
    for (const tab of [edit, clear, fresh]) assert.ok(!(await tab.text()).includes('010-0000-0000'), '이전 번호가 화면에 남지 않는다')
    assert.deepEqual(await a.cookies(), [])
    // 종료가 끝난 뒤의 새 입력은 새 세대로 열린 입력창에 남는다.
    await fresh.type('textarea', '합성 종료 뒤 새 입력')
    await sleep(500)
    assert.equal(await fresh.value('textarea'), '합성 종료 뒤 새 입력', '종료 뒤 새 입력은 남는다')
  })
  await check('real', 'C7 종료가 실패하면 ending 뒤에 고친 초안도 지우지 않는다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const b = await open(`${REAL}/`)
    await b.type('textarea', '합성 남을 초안')
    const del = proxy.hold('DELETE', SESSION, 'fail')
    await a.startEnd()
    await del.arrived
    await sleep(300)
    await b.replace('textarea', '합성 남을 초안 고침')
    del.release()
    assert.equal((await del.done).status, 503)
    await until(async () => (await a.eval('window.__ended')) === false, '종료 실패 확인')
    await sleep(500)
    assert.equal(await b.value('textarea'), '합성 남을 초안 고침', '종료가 실패하면 지우지 않는다')
    assert.equal(await a.serverWork(API), DRAFT.workLocation, '서버 세션도 그대로')
    // 다시 종료하면(이번엔 성공) 실패 전 기준이 아니라 새 시작 기준으로 판단한다: 고친 초안은 그때 있던 입력이므로 지운다.
    await a.startEnd()
    await a.ended()
    await until(async () => (await b.value('textarea')) === '', '재종료 때 삭제')
  })
  await check('real', 'C2 Web Locks 없이 종료 도중(서버는 끝냈고 응답 전) 다른 탭이 새 세션을 시작해도 새 세션의 조건·쿠키·화면이 남는다', async (open) => {
    const a = await open(`${REAL}/conditions`, { noLocks: true })
    await a.save()
    const del = proxy.hold('DELETE', SESSION, 'response')
    await a.startEnd()
    assert.equal(await del.arrived, 204)
    const n = await open(`${REAL}/conditions`, { noLocks: true })
    assert.equal(await n.eval('navigator.locks === undefined'), true, 'Web Locks 비활성')
    await until(async () => ['done', 'error'].includes((await n.state()).restore), '새 탭 준비')
    await n.save({ ...DRAFT, workLocation: '합성종료중새역' })
    del.release()
    await a.ended()
    await sleep(500)
    await assertCleared(a, '종료한 탭')
    assert.equal((await n.state()).saved, '합성종료중새역', '새 세션 탭의 화면은 그대로')
    assert.equal(await n.serverWork(API), '합성종료중새역', '새 세션의 조건은 서버에 남는다')
    assert.equal((await n.cookies()).length, 1, '쿠키는 새 세션 하나')
    assert.ok(!(await n.text()).includes(DRAFT.workLocation), '이전 세션 조건이 새 탭 화면에 섞이지 않는다')
  })
  // ── C2 4차(Codex 재현): 종료 전에 시작한 세션 시작의 응답(쿠키)이 종료 뒤에 도착 ──
  // 1) Web Locks 비활성 2) 두 시작 중 하나의 응답 보류 3) 먼저 받은 세션에 저장 4) 종료 5) 보류한 응답·쿠키 도착
  // 6) 종료 전 초안을 담은 PUT 7) GET. 수정 전: 6)이 204, 7)이 종료 전 초안을 돌려줬다.
  const lateStartAfterEnd = async (open, { strip }) => {
    proxy.stripRevoke = strip
    try {
      const a = await open(`${REAL}/conditions`, { noLocks: true })
      const b = await open(`${REAL}/conditions`, { noLocks: true })
      assert.equal(await b.eval('navigator.locks === undefined'), true, 'Web Locks 비활성')
      for (const tab of [a, b]) await until(async () => ['done', 'error'].includes((await tab.state()).restore), '탭 준비')
      const held = proxy.hold('POST', SESSION, 'response')
      await b.startSave({ ...DRAFT, workLocation: '합성종료전초안역' })
      assert.equal(await held.arrived, 204, '서버는 세션을 만들었고 응답(쿠키)만 보류')
      await a.save()
      await a.startEnd()
      await a.ended()
      held.release()
      const { setCookie, canceled } = await held.done
      assert.ok(!canceled && setCookie.length > 0, '늦은 Set-Cookie가 실제로 도착함')
      await until(async () => !(await b.state()).saving, '저장 정리')
      const late = { ...BODY, workLocation: '합성종료전초안역' }
      // 앱과 같은 머리글(이 탭이 아는 세대)을 실어 보낸다: 늦은 쿠키를 받은 낡은 탭의 실제 요청과 같다.
      const headers = await b.appHeaders()
      const put = await b.api('PUT', API, CONDITIONS, late, headers)
      const got = await b.api('GET', API, CONDITIONS, undefined, headers)
      return { a, b, put, got }
    } finally {
      proxy.stripRevoke = false
    }
  }
  // 대조군: 시작 무효화(C2 4차)만 뺀다. 8d23345의 초기화 세대 확인이 두 번째 방어로 남아 있으므로, 이제는 늦은 쿠키로도 저장·조회되지 않아야 한다.
  await check('real', 'C2 4차 대조군: 시작 무효화를 서버에 전하지 않아도 초기화 세대 확인이 늦은 쿠키의 종료 전 초안 저장·조회를 막는다', async (open) => {
    const { put, got } = await lateStartAfterEnd(open, { strip: true })
    assert.equal(put.status, 401, '세대 확인이 종료 전 초안 PUT을 막음')
    assert.ok(!got.body.includes('합성종료전초안역'), 'GET이 종료 전 초안을 돌려주지 않음')
  })
  await check('real', 'C2 4차 Web Locks 없이 종료 전에 시작한 세션 시작의 늦은 쿠키로 종료 전 초안을 저장·복원할 수 없고, 종료 뒤 새 세션은 정상이다', async (open) => {
    const revokes = proxy.revokes.length
    const { a, b, put, got } = await lateStartAfterEnd(open, { strip: false })
    assert.ok(proxy.revokes.slice(revokes).includes(`DELETE ${SESSION}`), '종료 요청이 진행 중이던 다른 탭의 시작을 함께 무효화')
    assert.equal(put.status, 401, '종료 전 초안 PUT 거부')
    assert.equal(JSON.parse(put.body).code, 'SESSION_EXPIRED')
    assert.ok(!got.body.includes('합성'), `종료 전 데이터가 조회되지 않음(${got.status})`)
    await assertCleared(a, '종료한 탭')
    await assertCleared(b, '늦은 시작 탭')
    // 종료 뒤 명시적으로 시작한 정상 세션: 저장·새로고침 복원·쿠키 하나
    const c = await open(`${REAL}/conditions`, { noLocks: true })
    await until(async () => ['done', 'error'].includes((await c.state()).restore), '새 탭 준비')
    await c.save({ ...DRAFT, workLocation: '합성종료뒤새역' })
    assert.equal(await c.serverWork(API), '합성종료뒤새역')
    assert.equal((await c.cookies()).length, 1, '살아 있는 쿠키는 새 세션 하나')
    await b.go(`${REAL}/conditions`)
    await until(async () => (await b.state()).saved === '합성종료뒤새역', '같은 브라우저의 다른 탭도 새 세션을 복원')
  })
  // ── C2 5차(Codex 재현): Web Locks·BroadcastChannel 모두 없음. 탭 A 초기화(DELETE 204) 뒤 탭 B가 이전 조건을 저장하면 204, GET이 복원했다 ──
  await check('real', 'C2 최초 세대 응답 전에는 화면에서 개인정보를 입력할 수 없다', async (open) => {
    const held = proxy.hold('GET', CONDITIONS, 'response')
    try {
      const tab = await open(`${REAL}/conditions`)
      await held.arrived
      assert.ok(await tab.eval("document.querySelector('input#cond-workLocation')?.matches(':disabled')"))
      held.release()
      await until(() => tab.eval("document.querySelector('input#cond-workLocation')?.matches(':enabled')"), '세대 확인 뒤 입력 가능')
    } finally {
      held.release()
    }
  })
  await check('real', 'C2 5차 Web Locks·BroadcastChannel 없이 다른 탭이 초기화한 뒤 이전 탭의 저장으로 조건이 복원되지 않고, 이후 새 저장은 정상이다', async (open) => {
    const opts = { noLocks: true, noChannel: true }
    const a = await open(`${REAL}/conditions`, opts)
    await a.save({ ...DRAFT, workLocation: '합성초기화전역' })
    const b = await open(`${REAL}/conditions`, opts)
    assert.deepEqual(await b.eval('[navigator.locks === undefined, typeof BroadcastChannel]'), [true, 'undefined'], 'Web Locks·BroadcastChannel 비활성')
    await until(async () => (await b.state()).saved === '합성초기화전역', '탭 B가 같은 세션 조건을 복원')
    await a.startEnd()
    await a.ended()
    await sleep(300)
    assert.equal((await b.state()).saved, '합성초기화전역', '알림이 없어 탭 B는 초기화를 모른다(재현 조건)')
    // 이전 입력을 이어 고쳐 저장한다(같은 값은 저장 요청을 보내지 않으므로). 수정 전에는 새 세션이 만들어져 PUT 204였다.
    const from = b.requests.length
    await b.startSave({ ...DRAFT, workLocation: '합성초기화전역고침' })
    await until(async () => !(await b.state()).saving, '탭 B 저장 처리')
    assert.ok(b.requests.slice(from).some((r) => r.startsWith('POST /api/session') || r.startsWith('PUT /api/session')), '탭 B가 실제로 시작·저장 요청을 보냄')
    await assertCleared(b, '초기화 전 탭 B')
    const c = await open(`${REAL}/conditions`, opts)
    await until(async () => ['done', 'error'].includes((await c.state()).restore), '새 탭 준비')
    assert.equal((await c.state()).saved, null, '어느 탭에서도 초기화 전 조건이 복원되지 않음')
    assert.equal(await c.serverWork(API), null, '서버에도 없음')
    assert.equal((await b.cookies()).length, 0, '초기화 전 탭의 저장으로 세션이 생기지 않음')
    // 지운 뒤 새로 입력한 저장은 정상(새 세션 하나)
    await b.save({ ...DRAFT, workLocation: '합성초기화뒤역' })
    assert.equal(await c.serverWork(API), '합성초기화뒤역')
    assert.equal((await b.cookies()).length, 1, '새 세션 쿠키 하나')
  })
  await check('real', 'C2 4차 Web Locks 없이 종료가 실패하면 진행 중이던 다른 탭의 시작을 무효화하지 않는다', async (open) => {
    const from = proxy.log.length // 프록시 기록은 실행 전체가 함께 쓴다. 이 검사 뒤의 요청만 본다.
    const a = await open(`${REAL}/conditions`, { noLocks: true })
    await a.save()
    const b = await open(`${REAL}/conditions`, { noLocks: true })
    await until(async () => (await b.state()).saved === DRAFT.workLocation, '다른 탭 복원')
    // 다른 탭의 시작이 진행 중(응답 보류)인 동안 종료가 실패한다.
    const post = proxy.hold('POST', SESSION, 'response')
    await b.startSave({ ...DRAFT, workLocation: '합성실패중저장역' })
    await post.arrived
    const del = proxy.hold('DELETE', SESSION, 'fail')
    await a.startEnd()
    await del.arrived
    del.release()
    assert.equal((await del.done).status, 503)
    await until(async () => (await a.eval('window.__ended')) === false, '종료 실패 확인')
    post.release()
    await until(async () => (await b.state()).saved === '합성실패중저장역', '진행 중이던 저장이 그대로 성공')
    assert.equal(await b.serverWork(API), '합성실패중저장역')
    await sleep(300)
    assert.ok(!proxy.log.slice(from).includes(`DELETE ${SESSION}/starts`), '종료가 실패했으면 시작 무효화를 보내지 않는다')
    await b.save({ ...DRAFT, workLocation: '합성실패뒤저장역' })
    assert.equal(await b.serverWork(API), '합성실패뒤저장역')
  })
  await check('ai', 'C2 4차 종료 뒤 새 상담은 새 세션으로 서버에 도착한다(늦은 시작 쿠키와 무관)', async (open) => {
    const log = join(temp, 'ai-calls.jsonl')
    const count = () => (existsSync(log) ? readFileSync(log, 'utf8').split('\n').filter(Boolean).length : 0)
    const tab = await open(`${AI}/chat`, { noLocks: true })
    await tab.lib('conditions-store', `(m) => { m.updateDraft(${JSON.stringify(DRAFT)}); return m.saveConditions().ok }`)
    await until(async () => (await tab.state()).saved === DRAFT.workLocation, '저장')
    await tab.startEnd()
    await tab.ended()
    const before = count()
    await tab.lib('chat-store', "(m) => m.askChat('합성 종료 뒤 새 질문입니다')")
    await until(() => count() > before, '새 상담의 분류 호출이 서버에 도착')
    await until(async () => (await tab.turns()).every((t) => t.status !== 'pending'), '상담 응답')
    const turns = await tab.turns()
    assert.equal(turns.length, 1, '새 상담이 만료로 지워지지 않는다')
    assert.ok(turns[0].query.includes('종료 뒤 새 질문'))
    const code = await tab.lib('chat-store', '(m) => m.getChatState().turns[0].error?.code ?? null')
    assert.notEqual(code, 'SESSION_EXPIRED', '새 세션으로 처리된다')
    assert.equal((await tab.cookies()).length, 1, '새 상담의 세션 쿠키 하나')
  })
  await check('ai', 'H3 첫 상담 응답 전에 새 대화를 누르면 서버 초기화가 가고, 생성 요청이 시작되지 않는다', async (open) => {
    const log = join(temp, 'ai-calls.jsonl')
    const before = existsSync(log) ? readFileSync(log, 'utf8').split('\n').filter(Boolean).length : 0
    const tab = await open(`${AI}/chat`)
    await until(() => tab.eval("Boolean(document.querySelector('textarea:enabled'))"), '세대 확인')
    await tab.lib('chat-store', "(m) => m.askChat('합성 첫 질문입니다')")
    await until(() => existsSync(log) && readFileSync(log, 'utf8').split('\n').filter(Boolean).length > before, '분류 호출 시작')
    await tab.lib('chat-store', '(m) => m.resetChat()')
    await until(() => tab.requests.includes('POST /api/chat/conversation/reset'), '서버 초기화 요청')
    await sleep(4000) // 분류가 끝났을 시간 + 생성이 시작됐다면 기록될 시간
    const events = readFileSync(log, 'utf8').split('\n').filter(Boolean).slice(before).map((l) => JSON.parse(l)).map((e) => `${e.purpose}:${e.event}`)
    // 시험 앱은 검색 단계가 없어 생성까지 가지 못하므로, 분류 호출이 서버에서 실제로 취소됐는지를 함께 확인한다.
    assert.deepEqual(events, ['intent:sent', 'intent:cancelled:cancelled'], '분류는 서버에서 취소되고 생성 호출은 시작되지 않는다')
    assert.equal((await tab.turns()).length, 0, '화면도 비운다')
  })
  await check('real', 'DEBUG 서버 로그에 입력 값·임의 JSON 키·토큰이 없다', async (open) => {
    const a = await open(`${REAL}/conditions`)
    await a.save()
    const [{ name, value }] = await a.cookies()
    const bad = { ...BODY, budget: { ...BODY.budget, 'nested-010-1234-5678': 1 }, 'top-900101-1234567': 'x' }
    const r = await a.api('PUT', API, CONDITIONS, bad, await a.appHeaders()) // 앱과 같은 세대·세션 머리글(없으면 본문을 읽기 전에 401)
    assert.equal(r.status, 400)
    assert.deepEqual(JSON.parse(r.body), { code: 'INVALID_INPUT', message: '입력한 내용을 확인해 주세요.', retryable: false })
    await until(() => backend.text.includes('extra_forbidden:body.budget.?'), 'DEBUG 로그')
    for (const secret of ['합성', '010-1234-5678', '900101-1234567', value, name]) assert.ok(!backend.text.includes(secret), '로그에 노출된 값 있음')
  })
}

async function mixedChecks() {
  await sharedSessionChecks('mixed', MIXED)
  await check('mixed', '세션은 실제 서버, 상담은 Mock으로 동작한다', async (open) => {
    const a = await open(`${MIXED}/conditions`)
    await a.save()
    assert.equal(await a.serverWork(API), DRAFT.workLocation)
    await a.link('/chat')
    await a.lib('chat-store', '(m) => m.askChat("전입신고는 언제까지 해야 하나요?")')
    await until(async () => (await a.text()).includes('개발용 예시 답변'), 'Mock 상담 답변')
    await a.shift(31)
    await until(async () => !(await a.text()).includes('개발용 예시 답변'), '탭 만료')
    assert.equal(await a.serverWork(API), DRAFT.workLocation)
  })
}

async function mockChecks() {
  const start = proxy.log.length
  // 화면 이동 뒤에도 Mock 시나리오(주소창 값)를 유지한다.
  const keepScenario = (tab) => tab.eval("(() => { const push = history.pushState.bind(history); history.pushState = (s, t, url) => push(s, t, url === '/chat' ? '/chat?mock=session-expired' : url) })()")
  const mockConditions = async (tab) => JSON.parse((await tab.api('GET', '', CONDITIONS)).body).conditions?.workLocation ?? null
  await check('mock', '저장 → 만료 때 탭의 Mock 세션까지 지우고 다시 저장할 수 있다', async (open) => {
    const a = await open(`${MOCK}/conditions`)
    await a.save()
    await a.shift(31)
    await until(async () => (await mockConditions(a)) === null, 'Mock 세션 삭제')
    await assertCleared(a, '만료된 탭')
    await a.save({ ...DRAFT, workLocation: '합성동래역' })
    assert.equal(await mockConditions(a), '합성동래역')
    await a.lib('conditions-store', '(m) => m.resetConditions()')
    await until(async () => (await mockConditions(a)) === null, '초기화')
  })
  await check('mock', '?mock=session-expired: 401이 상담 초안을 지운다', async (open) => {
    const a = await open(`${MOCK}/chat?mock=session-expired`)
    await until(async () => (await a.state()).notice === 'session-expired', '만료 처리')
    await a.lib('chat-store', '(m) => m.setChatDraft("합성 상담 초안")')
    await a.lib('session', '(m) => import("/src/api/session.ts").then((s) => s.fetchSessionConditions().catch(() => m.sessionMark?.()))')
    await until(async () => (await a.value('textarea')) === '', '초안 삭제')
  })
  await check('mock', 'B3 ?mock=session-expired: 홈에서 보낸 새 질문은 남아 답변까지 표시된다', async (open) => {
    const a = await open(`${MOCK}/?mock=session-expired`)
    await keepScenario(a)
    await a.type('textarea', '합성 새 질문입니다')
    await a.press('Enter')
    await until(async () => (await a.state()).notice === 'session-expired', '만료 처리')
    await until(async () => (await a.turns())[0]?.status === 'done', 'Mock 답변')
    assert.deepEqual((await a.turns()).map((t) => t.query), ['합성 새 질문입니다'])
    assert.ok((await a.text()).includes('개발용 예시 답변'))
  })
  await check('mock', 'B3 ?mock=session-expired: 홈에서 사진과 함께 보낸 새 질문과 사진이 남고, 보내지 않은 사진은 지운다', async (open) => {
    const attach = `async (m) => {
      const canvas = document.createElement('canvas')
      canvas.width = canvas.height = 64
      canvas.getContext('2d').fillRect(0, 0, 64, 64)
      const blob = await new Promise((done) => canvas.toBlob(done, 'image/png'))
      await m.attachImage(new File([blob], 'synthetic.png', { type: 'image/png' }))
      return m.getImageState().attachment !== null
    }`
    const attached = (tab) => tab.lib('image-store', '(m) => m.getImageState().attachment !== null')
    const a = await open(`${MOCK}/?mock=session-expired`)
    assert.equal(await a.lib('image-store', attach), true)
    await keepScenario(a)
    await a.type('textarea', '합성 사진 질문')
    await a.press('Enter')
    await until(async () => (await a.state()).notice === 'session-expired', '만료 처리')
    assert.equal(await attached(a), true)
    assert.deepEqual(await a.lib('chat-store', '(m) => m.getChatState().homeQuestions.map((q) => q.text)'), ['합성 사진 질문'])
    const b = await open(`${MOCK}/?mock=session-expired`)
    assert.equal(await b.lib('image-store', attach), true)
    await b.lib('session', `(m) => import('/src/api/session.ts').then((s) => s.fetchSessionConditions().catch(() => {}))`)
    assert.equal(await attached(b), false)
  })
  await check('mock', '?mock=session-slow: 만료 뒤 늦은 복원 응답을 버린다', async (open) => {
    const a = await open(`${MOCK}/chat?mock=session-slow`)
    await a.lib('chat-store', '(m) => m.setChatDraft("합성 상담 초안")')
    await a.shift(31)
    await sleep(4000)
    await assertCleared(a, '만료된 탭')
    assert.equal((await a.state()).notice, null)
  })
  await check('mock', '?mock=session-error: 저장 실패를 저장됨으로 표시하지 않는다', async (open) => {
    const a = await open(`${MOCK}/conditions?mock=session-error`)
    await until(async () => (await a.state()).restore === 'error', '복원 실패')
    await a.startSave()
    await until(async () => (await a.state()).error !== null, '저장 실패')
    assert.equal((await a.state()).saved, null)
  })
  await check('mock', '실제 백엔드로 나간 요청이 없다', async () => { assert.equal(proxy.log.length, start) })
}

async function expiryChecks() {
  // 서버의 1분 미사용 만료를 실제로 기다린다. 여러 확인이 한 번의 대기를 함께 쓰도록 준비 → 대기 → 확인 순서로 실행한다.
  if (groups && !groups.includes('expiry')) return
  const contexts = []
  for (let i = 0; i < 7; i++) {
    const context = await newContext()
    contexts.push(context)
    const tab = await Tab.open(context, `${SHORT}/conditions`)
    await tab.save()
    browser.listeners.delete(tab.listener)
    await browser.send('Target.closeTarget', { targetId: tab.targetId })
  }
  // B4 준비: 조회 요청을 서버에 도착시키지 않은 채 같은 쿠키로 저장을 성공시킨다.
  const b4Context = await newContext()
  const b4 = await Tab.open(b4Context, `${SHORT}/conditions`)
  await b4.save()
  let b4Problem = null
  let b4Get
  try {
    const [b4Cookie] = await b4.cookies()
    b4Get = proxyShort.hold('GET', CONDITIONS, 'request')
    await b4.lib('client', `(m) => { m.apiGet('${CONDITIONS}', { timeoutMs: 180000 }).then((v) => { window.__late = JSON.stringify(v) }, (e) => { window.__late = e.code }) }`, 'api')
    await b4Get.arrived
    await b4.save({ ...DRAFT, workLocation: '합성연산동' })
    assert.deepEqual((await b4.cookies()).map((c) => c.value), [b4Cookie.value], '같은 세션에 저장')
  } catch (error) {
    b4Problem = error // 다른 확인은 계속하고, 아래 B4 확인에서 실패로 기록한다.
  }
  console.log('  서버 1분 미사용 만료를 기다리는 중…')
  await sleep(62_000)

  await record('expiry', 'B4 같은 세션에 저장한 뒤의 실제 만료 401은 화면의 조건을 지운다', async () => {
    if (b4Problem) throw b4Problem
    assert.equal((await b4.state()).saved, '합성연산동')
    b4Get.release()
    assert.equal((await b4Get.done).status, 401)
    await until(async () => (await b4.eval('window.__late ?? null')) !== null, '늦은 응답 처리')
    await until(async () => (await b4.state()).notice === 'session-expired', '만료 처리')
    await assertCleared(b4, '만료된 탭')
    assert.equal(await b4.serverWork(API_SHORT), null)
  })
  browser.listeners.delete(b4.listener)
  await closeContext(b4Context)

  // 8d23345: 첫 세션 확인 전에는 입력이 잠긴다. 만료(401)는 화면을 열 때의 첫 확인에서 알게 되고, 지운 뒤 새 세대를 받아 다시 입력할 수 있다.
  await check('expiry', '실제 401 SESSION_EXPIRED: 확인 전 입력 잠금, 만료 안내 뒤 새 입력 가능', async (open) => {
    const tab = await open()
    const get = proxyShort.hold('GET', CONDITIONS, 'response')
    await tab.go(`${SHORT}/chat`)
    assert.equal(await get.arrived, 401)
    await until(() => tab.eval('document.querySelector("textarea")?.matches(":disabled") === true'), '확인 전 입력 잠김')
    get.release()
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 처리', 5000) // 지울 초안이 없어 화면 문구 대신 상태로 확인
    await tab.type('textarea', '합성 만료 뒤 새 초안')
    await sleep(300)
    assert.equal(await tab.value('textarea'), '합성 만료 뒤 새 초안', '만료 처리 뒤의 새 입력은 남는다')
  }, contexts[0])
  await check('expiry', 'B2 늦은 GET 401 응답이 다른 탭의 새 세션 쿠키·조건을 지우지 않는다', async (open) => {
    const tab = await open()
    const [old] = await tab.cookies()
    const get = proxyShort.hold('GET', CONDITIONS, 'response')
    await tab.go(`${SHORT}/chat`)
    assert.equal(await get.arrived, 401)
    const c = await open(`${SHORT}/`)
    // 실제 화면처럼 첫 세션 확인으로 입력이 열린 뒤에 저장한다(8d23345: 확인 전 입력 잠금).
    await until(async () => !['none', undefined, null].includes(await c.lib('session', '(m) => m.currentGeneration()')), '입력 열림')
    await c.save()
    assert.equal(await c.serverWork(API_SHORT), DRAFT.workLocation)
    get.release()
    const { setCookie, canceled } = await get.done
    assert.ok(!canceled && setCookie.some((k) => k.startsWith(`${old.name}=`) && /Max-Age=0/i.test(k)), '이전 쿠키 삭제가 실제로 도착함')
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 처리')
    assert.equal(await c.serverWork(API_SHORT), DRAFT.workLocation)
    assert.equal((await c.state()).saved, DRAFT.workLocation)
    assert.ok((await c.cookies()).some((k) => k.name !== old.name))
  }, contexts[1])
  await check('expiry', 'B2 앱을 거치지 않은 늦은 GET 401 응답도 새 세션 쿠키를 지우지 않는다', async (open) => {
    const tab = await open(`${SHORT}/`)
    const get = proxyShort.hold('GET', CONDITIONS, 'response')
    await tab.startRaw('GET', API_SHORT, CONDITIONS)
    assert.equal(await get.arrived, 401)
    await tab.save()
    assert.equal(await tab.serverWork(API_SHORT), DRAFT.workLocation)
    const before = (await tab.cookies()).map((k) => k.value)
    get.release()
    assert.equal((await tab.rawResult()).status, 401)
    assert.equal(await tab.serverWork(API_SHORT), DRAFT.workLocation)
    assert.ok((await tab.cookies()).every((k) => before.includes(k.value)) && (await tab.cookies()).length > 0)
  }, contexts[6])
  // 8d23345: 첫 확인(401) 응답을 받기 전에는 같은 탭도 새 세션을 시작·저장하지 못한다(초기화 전 세대). 그래서 '새 저장 뒤의 늦은 401'은
  // 생기지 않는다. 대신 확인이 멈춘 동안의 저장 시도는 서버에 아무것도 남기지 않고, 만료 처리 뒤의 새 저장은 늦은 응답에 지워지지 않음을 본다.
  await check('expiry', 'B2·B4 첫 확인이 멈춘 동안의 저장은 막히고, 만료 처리 뒤 새 저장은 그대로 남는다', async (open) => {
    const get = proxyShort.hold('GET', CONDITIONS, 'response')
    const tab = await open(`${SHORT}/`)
    assert.equal(await get.arrived, 401)
    await tab.startSave()
    await until(async () => (await tab.state()).saving === false, '막힌 저장 정리')
    assert.notEqual((await tab.state()).saved, DRAFT.workLocation, '확인 전 저장은 반영되지 않음')
    get.release() // 저장이 진행 중이던 첫 확인(복원)을 취소했을 수 있다(기존 동작). 만료는 저장의 401로도 알게 된다.
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 처리')
    await until(async () => !['none', undefined, null].includes(await tab.lib('session', '(m) => m.currentGeneration()')), '새 세대 확인')
    await tab.save()
    await sleep(500) // 늦은 알림·응답이 화면을 지우는지 볼 시간
    assert.equal((await tab.state()).saved, DRAFT.workLocation)
    assert.equal(await tab.serverWork(API_SHORT), DRAFT.workLocation)
  }, contexts[2])
  await check('expiry', 'B3 만료 뒤 홈에서 보낸 새 질문이 실제 API 모드에서 사라지지 않는다(상담 API는 미구현)', async (open) => {
    const tab = await open(`${SHORT}/`)
    // 8d23345: 홈도 입력 전에 세션을 확인하므로 만료는 화면을 열 때 알게 된다. 만료 처리 뒤 새로 보낸 질문은 사라지지 않아야 한다.
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 처리')
    await tab.type('textarea', '합성 새 질문입니다')
    await tab.press('Enter')
    await until(async () => (await tab.turns())[0]?.status === 'error', '미구현 안내')
    assert.deepEqual((await tab.turns()).map((t) => t.query), ['합성 새 질문입니다'])
    const text = await tab.text()
    assert.ok(text.includes('합성 새 질문입니다') && !text.includes(DRAFT.workLocation), '새 질문만 남고 이전 조건은 없음')
    assert.equal(tab.requests.filter((r) => r === 'POST /api/chat').length, 1, '중복 전송 없음')
  }, contexts[3])
  await check('expiry', 'B3 혼합 모드에서 새 질문이 Mock 답변까지 정상 처리된다', async (open) => {
    const tab = await open(`${MIXED_SHORT}/`)
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 처리') // 첫 세션 확인에서 만료(8d23345)
    await tab.type('textarea', '합성 새 질문입니다')
    await tab.press('Enter')
    await until(async () => (await tab.turns())[0]?.status === 'done', 'Mock 답변')
    assert.deepEqual((await tab.turns()).map((t) => t.query), ['합성 새 질문입니다'])
    // 이어지는 질문도 정상 처리되고, 새 세션 저장도 된다.
    await tab.lib('chat-store', '(m) => m.askChat("합성 다음 질문")')
    await until(async () => (await tab.turns())[1]?.status === 'done', '다음 답변')
    await tab.save()
    assert.equal(await tab.serverWork(API_SHORT), DRAFT.workLocation)
  }, contexts[4])
  await check('expiry', '만료 뒤 화면 안내와 새 저장이 정상 동작한다', async (open) => {
    const tab = await open(`${SHORT}/conditions`)
    await until(async () => (await tab.state()).notice === 'session-expired', '만료 안내')
    await assertCleared(tab, '만료된 탭')
    assert.deepEqual(await tab.cookies(), [], '만료된 쿠키 삭제')
    await tab.save()
    assert.equal(await tab.serverWork(API_SHORT), DRAFT.workLocation)
  }, contexts[5])
}

async function main() {
  assert.ok(PYTHON, 'backend/.venv가 필요합니다.')
  assert.ok(CHROME, 'Chrome을 찾지 못했습니다. CHROME_PATH를 지정하세요.')
  // 고른 그룹에 필요한 서버만 띄운다(그룹을 고르지 않으면 전부). 메모리가 적은 장비에서 집중 검증할 때 쓴다.
  const want = (...names) => !groups || names.some((name) => groups.includes(name))
  proxy = await Proxy.start(8010, 8012)
  proxies.push(proxy)
  proxyShort = await Proxy.start(8011, 8013)
  proxies.push(proxyShort)
  const health = []
  if (want('real', 'mixed', 'mock')) {
    backend = startBackend(8012, [REAL, MIXED, MOCK].join(','))
    health.push('http://127.0.0.1:8012/api/health/live')
  }
  if (want('expiry')) {
    startBackend(8013, [SHORT, MIXED_SHORT].join(','), 1)
    health.push('http://127.0.0.1:8013/api/health/live')
  }
  // 백엔드가 먼저 준비된 뒤 Vite를 띄운다. 동시에 띄우면 Vite의 첫 의존성 준비와 백엔드 import가 CPU를 다투어
  // 첫 실행에서 준비 시간 초과가 났다(D-1). 어느 쪽이 늦었는지 메시지로 구분한다.
  if (want('ai')) {
    startBackend(8014, AI, 30, { factory: 'tests.e2e_app:create', extra: { E2E_AI_LOG: join(temp, 'ai-calls.jsonl'), E2E_AI_DELAY_S: '3' } })
    health.push('http://127.0.0.1:8014/api/health/live')
  }
  await Promise.all(health.map(up))
  // Vite는 하나씩 띄워 준비된 뒤 다음을 띄운다(D-1). 6개를 동시에 띄우면 첫 의존성 준비가 겹쳐 node 합계가 1.2GB까지 올라,
  // 8GB 장비에서 여유 메모리가 1~3MB로 떨어지고 초당 최대 19만 페이지를 교체하며 준비 단계가 20초 안에 끝나지 않았다(실측).
  // 준비가 끝난 뒤의 node 합계는 약 200MB다. 제한 시간은 늘리지 않는다.
  const origins = []
  for (const [port, origin, env, group] of [
    [5190, REAL, { VITE_USE_MOCK: 'false', VITE_API_BASE_URL: API }, 'real'],
    [5195, AI, { VITE_USE_MOCK: 'false', VITE_API_BASE_URL: API_AI }, 'ai'],
    [5193, SHORT, { VITE_USE_MOCK: 'false', VITE_API_BASE_URL: API_SHORT }, 'expiry'],
    [5191, MIXED, { VITE_USE_MOCK: 'true', VITE_MOCK_DISABLE: 'session', VITE_API_BASE_URL: API }, 'mixed'],
    [5192, MOCK, { VITE_USE_MOCK: 'true', VITE_API_BASE_URL: '' }, 'mock'],
    [5194, MIXED_SHORT, { VITE_USE_MOCK: 'true', VITE_MOCK_DISABLE: 'session', VITE_API_BASE_URL: API_SHORT }, 'expiry'],
  ]) {
    if (!want(group)) continue
    origins.push(origin)
    startVite(port, env)
    await up(origin)
    // 첫 응답(index.html)은 의존성 준비 전에도 온다. 진입 모듈은 의존성 최적화가 끝나야 답하므로 여기까지 기다려 준비가 겹치지 않게 한다.
    await up(`${origin}/src/main.tsx`)
  }
  await Promise.all(health.map(up))
  const chrome = launch(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${join(temp, 'profile')}`, '--no-first-run', '--no-default-browser-check', '--disable-background-timer-throttling', '--disable-renderer-backgrounding', 'about:blank'])
  const endpoint = await until(() => /DevTools listening on (ws:\S+)/.exec(chrome.text)?.[1], 'Chrome 시작')
  browser = await Cdp.connect(endpoint)
  const { product } = await browser.send('Browser.getVersion')
  console.log(`${product} · 대상 ${ROOT === HERE ? '현재 작업 트리' : 'MOVEHOME_ROOT 사본'}`)
  // Vite의 첫 의존성 준비로 생기는 새로고침이 검증에 섞이지 않게 먼저 열어 둔다.
  for (const origin of origins) {
    const context = await newContext()
    const tab = await Tab.open(context, `${origin}/conditions`)
    await until(async () => ['done', 'error'].includes((await tab.state()).restore), `${origin} 준비`)
    await tab.go(`${origin}/chat`)
    await sleep(500)
    browser.listeners.delete(tab.listener)
    await closeContext(context)
  }
  if (want('real', 'ai')) await realChecks()
  if (want('mixed')) await mixedChecks()
  if (want('mock')) await mockChecks()
  if (want('expiry')) await expiryChecks()
}

async function cleanup() {
  const problems = []
  const step = async (what, run) => {
    try {
      await run()
    } catch (error) {
      problems.push(`${what}: ${error.message}`)
    }
  }
  await step('Chrome', async () => browser?.close())
  for (const child of children) await step('프로세스', () => stop(child))
  for (const one of proxies) await step('프록시', () => within(one.stop(), 5000, '프록시 종료'))
  // rmSync는 쓰지 않는다. Windows의 Node 24.12에서 한글이 든 경로를 재귀 삭제하면 프로세스가 비정상 종료한다.
  for (const dir of caches) await step('Vite 캐시', () => rm(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 }))
  await step('임시 폴더', () => rm(temp, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 }))
  return problems
}

let failure = null
try {
  await main()
} catch (error) {
  failure = error
  console.error(error)
}
const problems = await cleanup()
const passed = results.filter(Boolean).length
console.log(`\nE2E 전체 ${results.length} · 통과 ${passed} · 실패 ${results.length - passed}${problems.length > 0 ? ` · 정리 실패 ${problems.join(', ')}` : ' · 정리 완료'}`)
// process.exit()로 끊지 않는다. Windows의 Node 24.12에서 닫히는 중인 연결이 있으면 libuv 단언으로 비정상 종료한다.
// 모든 자원을 닫았으므로 이벤트 루프가 비면 아래 종료 코드로 끝난다.
process.exitCode = !failure && problems.length === 0 && results.length > 0 && passed === results.length ? 0 : 1
