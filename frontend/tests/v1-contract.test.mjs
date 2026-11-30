// v1.0 추가 응답 필드 계약 시험(2026-11-29): 상담 clarify(conditions·location)·classifier, 사진 analysisMode, 위치 자동완성.
// 실제 API 모드로 프론트 검증 함수만 확인한다(외부 호출 없음, 합성 값).
import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { createServer } from 'vite'

let vite, chat, locations
let served = null

before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  process.env.VITE_MOCK_DISABLE = ''
  process.env.VITE_API_BASE_URL = 'http://backend.test'
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  chat = await vite.ssrLoadModule('/src/api/chat.ts')
  locations = await vite.ssrLoadModule('/src/api/locations.ts')
  globalThis.fetch = async (url) => {
    served.url = String(url)
    return new Response(JSON.stringify(served.body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
})
after(async () => { await vite?.close() })

const noEvidence = (extra) => ({ messageId: 'msg_n0', intent: 'neighborhood', noEvidence: true, answer: null, sources: [], result: null, ...extra })

test('상담: 생활 조건·위치 되묻기와 규칙 분류 표시를 받고, 모르는 값은 거부한다', () => {
  assert.equal(chat.isValidChatResponse(noEvidence({ clarify: 'conditions', classifier: 'rule' })), true)
  assert.equal(chat.isValidChatResponse(noEvidence({ intent: 'school', clarify: 'location' })), true)
  assert.equal(chat.isValidChatResponse(noEvidence({ clarify: 'workplace' })), false)
  assert.equal(chat.isValidChatResponse(noEvidence({ classifier: 'keyword' })), false)
})

test('상담: 전용 화면 안내(guide)는 해당 의도·결과 없음일 때만 받는다', () => {
  const guide = (extra) => ({ messageId: 'msg_g1', intent: 'neighborhood', guide: 'neighborhoods', noEvidence: false, answer: '동네 추천 화면 안내', sources: [], result: null, ...extra })
  assert.equal(chat.isValidChatResponse(guide({})), true)
  assert.equal(chat.isValidChatResponse(guide({ intent: 'benefit', guide: 'benefits', classifier: 'rule' })), true)
  assert.equal(chat.isValidChatResponse(guide({ guide: 'benefits' })), false) // 의도와 이동 화면이 다르면 거부
  assert.equal(chat.isValidChatResponse(guide({ intent: 'school', guide: 'schools' })), false)
  assert.equal(chat.isValidChatResponse(guide({ result: { neighborhoods: [] } })), false) // 안내에 결과를 섞지 않는다
  assert.equal(chat.isValidChatResponse(guide({ noEvidence: true, answer: null })), false)
  assert.equal(chat.isValidChatResponse(guide({ answer: ' ' })), false)
  assert.equal(chat.isValidChatResponse(guide({ guide: '__proto__' })), false)
})

test('상담: 동네 의도의 실제 결과(행정동 1곳 정보)를 받는다', () => {
  const entry = { id: '2623010100', rank: 1, name: '합성1동', district: '부산진구', center: { lat: 35.1, lng: 129.0 }, reason: '부산진구 합성1동 정보예요.',
    rent: { avgMonthly: 46, avgDeposit: 1913 }, station: { name: '합성', line: '1호선', distanceM: 190 }, facilityCounts: null,
    sources: [{ title: '합성 행정동', provider: '테스트', url: 'https://example.org/dong', baseDate: null }] }
  const body = { messageId: 'msg_n1', intent: 'neighborhood', noEvidence: false, answer: entry.reason, sources: entry.sources, result: { neighborhoods: [entry] } }
  assert.equal(chat.isValidChatResponse(body), true)
})

test('위치 자동완성: 숫자가 든 주소는 묻지 않고, 후보 형식을 검증한다', async () => {
  assert.equal(locations.canSuggest('서면'), true)
  assert.equal(locations.canSuggest('중앙대로 123'), false)
  assert.equal(locations.canSuggest(''), false)
  served = { body: { items: [{ label: '서면역', kind: 'station', detail: '1호선, 2호선' }, { label: '부산진구 부전1동', kind: 'dong', detail: null }] } }
  const items = await locations.suggestLocations('서면')
  assert.equal(items.length, 2)
  assert.match(served.url, /\/api\/locations\/suggest\?q=%EC%84%9C%EB%A9%B4$/)
  served = { body: { items: [{ label: '서면역', kind: 'address', detail: null }] } }
  await assert.rejects(locations.suggestLocations('서면'))
})

test('사진: 로컬 글자 인식(analysisMode)을 받고 모르는 값은 거부한다', async () => {
  const image = await vite.ssrLoadModule('/src/api/image.ts')
  const body = { messageId: 'msg_i1', masked: true, imageType: 'notice', noEvidence: false, answer: '요약', sources: [],
    notice: { title: '합성 안내', summary: '- 합성', deadline: '12월 5일까지', items: ['도시락'] }, waste: null, analysisMode: 'local' }
  assert.equal(image.isValidImageResponse(body), true)
  assert.equal(image.isValidImageResponse({ ...body, analysisMode: 'cloud' }), false)
})
