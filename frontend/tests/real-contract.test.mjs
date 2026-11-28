// 실제 백엔드 응답 계약 시험(FR-007·008·009·015·016). 실행: node --test tests/real-contract.test.mjs
// - fixtures/real-api/*.json은 백엔드 코드가 합성 자료로 만든 실제 응답이다(학교·동네·역·시설 모두 가짜 값, 외부 호출 없음).
// - 실제 API 모드(VITE_USE_MOCK=false)로 프론트 API 함수가 이 응답을 그대로 받는지, 변조한 응답은 거부하는지 확인한다.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, before, test } from 'node:test'
import { createServer } from 'vite'

const fixture = (name) => JSON.parse(readFileSync(new URL(`./fixtures/real-api/${name}.json`, import.meta.url), 'utf8'))
let vite, schools, neighborhoods, errors
let served = null

before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  process.env.VITE_MOCK_DISABLE = ''
  process.env.VITE_API_BASE_URL = 'http://backend.test'
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  schools = await vite.ssrLoadModule('/src/api/schools.ts')
  neighborhoods = await vite.ssrLoadModule('/src/api/neighborhoods.ts')
  errors = await vite.ssrLoadModule('/src/api/errors.ts')
  globalThis.fetch = async (url, init) => {
    served.request = { url: String(url), body: init?.body ? JSON.parse(init.body) : null }
    return new Response(JSON.stringify(served.body), { status: served.status, headers: { 'Content-Type': 'application/json' } })
  }
})
after(async () => { await vite?.close() })

const serve = (data) => { served = { ...structuredClone(data) }; return served }

test('학교 조회: 실제 응답을 받고 주소는 URL이 아니라 본문으로 보낸다', async () => {
  const sent = serve(fixture('schools-search'))
  const body = await schools.searchSchools('합성역', 2000)
  assert.equal(body.locationFound, true)
  assert.deepEqual(body.schools.map((s) => s.level), ['elementary', 'middle', 'high'])
  assert.ok(body.schools.every((s) => s.distanceM <= 2000 && s.center))
  assert.ok(body.coverage && body.sources.length >= 2)
  assert.equal(sent.request.url, 'http://backend.test/api/schools/search')
  assert.deepEqual(sent.request.body, { query: '합성역', radiusM: 2000 })
})

test('학교 조회: 반경 밖 거리·Mock 표시·다른 반경 응답은 거부한다', async () => {
  for (const tamper of [
    (b) => { b.schools[0].distanceM = 2500 },
    (b) => { b.isMock = true },
    (b) => { b.radiusM = 5000 },
    (b) => { b.sources = [] },
  ]) {
    const data = fixture('schools-search')
    tamper(data.body)
    serve(data)
    await assert.rejects(schools.searchSchools('합성역', 2000), (err) => err.code === 'INVALID_RESPONSE')
  }
})

test('학교 조회: 주소 변환 불가·자료 미확보는 고정 문구의 오류로 구분된다', async () => {
  serve(fixture('schools-geocoder-unavailable'))
  await assert.rejects(schools.searchSchools('부산 어딘가 1', 2000), (err) => {
    const safe = schools.safeSchoolError(err)
    return err.code === 'GEOCODER_UNAVAILABLE' && safe.retryable === false && /도시철도역 이름이나 학교 이름/.test(safe.message)
  })
  assert.match(errors.fallbackMessage('DATA_UNAVAILABLE'), /자료가 아직 준비되지/)
})

test('동네 추천: 실제 응답(상위 3곳·근거·출처)을 받는다', async () => {
  serve(fixture('recommend'))
  const body = await neighborhoods.recommendNeighborhoods({ workLocation: '합성역', householdType: 'single', housingType: 'monthly', budget: { depositMax: 1000, monthlyRentMax: 60 }, facilities: ['cafe'] })
  assert.equal(body.neighborhoods.length, 3)
  assert.deepEqual(body.neighborhoods.map((n) => n.rank), [1, 2, 3])
  assert.ok(body.neighborhoods.every((n) => n.reason.includes('점') && n.station?.center && n.facilities?.length))
  assert.equal(body.coverage.complete, true)
})

test('동네 추천: 일부 자료 미확보는 결과와 함께 불완전 표시를 받고, 전체 미확보는 DATA_UNAVAILABLE이다', async () => {
  serve(fixture('recommend-partial'))
  const partial = await neighborhoods.recommendNeighborhoods({ workLocation: '합성역', householdType: 'single', housingType: 'monthly', budget: { depositMax: 1000, monthlyRentMax: 60 }, facilities: ['cafe'] })
  assert.equal(partial.coverage.complete, false)
  assert.ok(partial.coverage.notes.some((n) => n.includes('전월세')))
  assert.ok(partial.neighborhoods.every((n) => n.rent === null))
  serve(fixture('recommend-unavailable'))
  await assert.rejects(neighborhoods.recommendNeighborhoods({ workLocation: '합성역', householdType: 'single', housingType: 'monthly', budget: { depositMax: 1000, monthlyRentMax: 60 }, facilities: ['cafe'] }),
    (err) => err.code === 'DATA_UNAVAILABLE' && err.retryable === false)
})

test('동네 추천: 4곳 이상·순위 중복·출처 없는 응답은 거부한다', async () => {
  for (const tamper of [
    (b) => { b.neighborhoods.push({ ...b.neighborhoods[0], id: 'x1', rank: 4 }) },
    (b) => { b.neighborhoods[1].rank = 1 },
    (b) => { b.neighborhoods[0].sources = [] },
  ]) {
    const data = fixture('recommend')
    tamper(data.body)
    serve(data)
    await assert.rejects(neighborhoods.recommendNeighborhoods({ workLocation: '합성역', householdType: 'single', housingType: 'monthly', budget: { depositMax: 1000, monthlyRentMax: 60 }, facilities: ['cafe'] }),
      (err) => err.code === 'INVALID_RESPONSE')
  }
})

test('동네 비교: 요청한 동네의 전세·월세·표본 수·역 거리·시설 결과를 받는다', async () => {
  const data = fixture('compare')
  const ids = data.body.neighborhoods.map((n) => n.id)
  const sent = serve(data)
  const body = await neighborhoods.compareNeighborhoods(ids)
  assert.deepEqual(sent.request.body, { ids })
  const first = body.neighborhoods[0]
  assert.ok(first.rent.monthlySamples >= 3 && 'jeonseAvgDeposit' in first.rent && first.station.distanceM >= 0)
  assert.deepEqual(first.facilityCounts, { cafe: 15 })
  assert.equal(first.facilityCountsAtLeast.cafe, true)
  serve(data)
  await assert.rejects(neighborhoods.compareNeighborhoods([ids[0], '2600000099']), (err) => err.code === 'INVALID_RESPONSE')
})
