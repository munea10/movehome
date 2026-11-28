// 관리자 응답 검증·CSRF 머리글·데이터 출처 상태(FR-017·018, NFR-007). 합성 응답만 쓴다. 실행: npm test
import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { mkdtempSync, realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'vite'

const ROOT = realpathSync.native(process.cwd())
let vite
let admin
let sources
const realFetch = globalThis.fetch
before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  process.env.VITE_MOCK_DISABLE = ''
  process.env.VITE_API_BASE_URL = 'http://backend.test'
  vite = await createServer({ root: ROOT, cacheDir: mkdtempSync(join(tmpdir(), 'movehome-vite-')), server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  admin = await vite.ssrLoadModule('/src/api/admin.ts')
  sources = await vite.ssrLoadModule('/src/api/data-sources.ts')
})
after(async () => {
  globalThis.fetch = realFetch
  await vite?.close()
})

const CSRF = 'synthetic_csrf_token_value_123456'

test('실제 서버 로그인은 CSRF 토큰이 있어야 인정한다', () => {
  assert.equal(admin.isValidLogin({ authenticated: true, csrfToken: CSRF, expiresAt: '2026-11-29T08:00:00+00:00' }), true)
  assert.equal(admin.isValidLogin({ authenticated: true }), false)
  assert.equal(admin.isValidLogin({ authenticated: true, csrfToken: 'x' }), false)
  assert.equal(admin.isValidLogin({ authenticated: true, csrfToken: CSRF, isMock: true }), false)
})

const item = (fields) => ({
  dataset: 'stations', dataId: 'DATA-03', name: '도시철도 역정보', kind: 'structured', cycle: '노선 변경 시', runnable: false,
  unavailableReason: 'NOT_INTEGRATED', unavailableText: '수집기 없음', status: 'never', lastJob: null, lastSuccessAt: null,
  lastProcessedCount: null, sourceBaseDate: null, sourceCollectedAt: null,
  schedule: { automatic: false, enabled: false, policy: '수동 실행', nextRunAt: null, lastRun: null }, ...fields,
})

test('데이터 상태: 실행 불가는 사유가 있어야 하고, 작업 기록은 같은 데이터 종류여야 한다', () => {
  assert.equal(admin.isValidDatasets({ items: [item({})], schedulerEnabled: false }), true)
  assert.equal(admin.isValidDatasets({ items: [item({ unavailableReason: null })], schedulerEnabled: false }), false)
  assert.equal(admin.isValidDatasets({ items: [item({ runnable: true, unavailableReason: 'X' })], schedulerEnabled: false }), false)
  const job = { jobId: 'a1', dataset: 'benefits', status: 'failed', processedCount: null, finishedAt: '2026-11-29T01:00:00+09:00', baseDate: null, failureCode: 'SOURCE_PARTIAL', keptExistingData: true }
  assert.equal(admin.isValidDatasets({ items: [item({ lastJob: job })], schedulerEnabled: false }), false)
  assert.equal(admin.isValidDatasets({ items: [item({ lastJob: { ...job, dataset: 'stations' }, status: 'failed' })], schedulerEnabled: false }), true)
  assert.equal(admin.isValidDatasets({ items: [item({}), item({})], schedulerEnabled: false }), false)
})

test('갱신 실행과 로그아웃은 CSRF 머리글을 보낸다', async () => {
  const seen = []
  globalThis.fetch = async (url, init) => {
    seen.push({ url: String(url), headers: init.headers ?? {} })
    if (String(url).endsWith('/logout')) return new Response(null, { status: 204 })
    return new Response(JSON.stringify({ jobId: 'job-1', dataset: 'benefits', status: 'queued', processedCount: null, finishedAt: null, baseDate: null, failureCode: null, keptExistingData: null }), { status: 202, headers: { 'Content-Type': 'application/json' } })
  }
  await admin.startAdminJob('benefits', CSRF)
  await admin.adminLogout(CSRF)
  assert.equal(seen[0].headers[admin.ADMIN_CSRF_HEADER], CSRF)
  assert.equal(seen[1].headers[admin.ADMIN_CSRF_HEADER], CSRF)
  assert.ok(!seen[0].url.includes(CSRF))
})

const source = (fields) => ({ id: 'DATA-01', name: '혜택', agency: '행정안전부', usageTerms: '제한 없음', updateCycle: '주 1회', baseDate: null, url: 'https://www.data.go.kr/x', ...fields })

test('데이터 출처 상태: 실제 데이터는 성공 수집일이 있어야 한다', () => {
  const ok = (fields) => sources.isValidList({ items: [source(fields)] })
  assert.equal(ok({}), true) // 확장 필드 없는 이전 형식
  assert.equal(ok({ status: 'collected', statusLabel: '실제 데이터', lastCollectedAt: '2026-11-26', lastAttemptFailed: true }), true)
  assert.equal(ok({ status: 'collected', statusLabel: '실제 데이터', lastCollectedAt: null, lastAttemptFailed: false }), false)
  assert.equal(ok({ status: 'internal_only', statusLabel: '내부 검증용', lastCollectedAt: null, lastAttemptFailed: false }), true)
  assert.equal(ok({ status: 'approved', statusLabel: '?', lastCollectedAt: null, lastAttemptFailed: false }), false)
  assert.equal(ok({ status: 'not_collected', statusLabel: '미수집', lastCollectedAt: null }), false)
})
