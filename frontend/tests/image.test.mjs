// 사진 질문·혜택 근거 응답 검증과 화면 보관 변환(FR-011·013·014). 합성 응답만 쓴다. 실행: npm test
import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { mkdtempSync, realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'vite'

const ROOT = realpathSync.native(process.cwd())
let vite
let image
let chat
let store
before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  process.env.VITE_MOCK_DISABLE = ''
  process.env.VITE_API_BASE_URL = 'http://backend.test'
  vite = await createServer({ root: ROOT, cacheDir: mkdtempSync(join(tmpdir(), 'movehome-vite-')), server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  image = await vite.ssrLoadModule('/src/api/image.ts')
  chat = await vite.ssrLoadModule('/src/api/chat.ts')
  store = await vite.ssrLoadModule('/src/lib/image-store.ts')
})
after(async () => { await vite?.close() })

const SOURCE = { title: '생활쓰레기배출정보', provider: '행정안전부 표준데이터(DATA-04)', url: 'https://www.data.go.kr/data/15025450/standard.do', baseDate: '2026-10-01' }
const ZONE = { managementArea: '가 구역', targetArea: '합성동', method: '종량제 봉투', daysRaw: '월,수,금', days: [], time: null, timeRaw: '19:00 ~ 23:00', place: '집 앞', uncollectedDays: '토요일', baseDate: '2026-10-01' }
const waste = (fields, sources = [SOURCE]) => ({
  messageId: 'msg_abc', masked: false, imageType: 'waste', noEvidence: false, answer: '배출 안내', notice: null, sources,
  waste: { itemName: '합성 물품', district: '동래구', method: null, days: [], time: null, category: 'general', categoryLabel: '생활쓰레기(종량제)',
    place: null, exceptions: null, baseDate: null, zones: [], ...fields },
})

test('확정 안내만 배출 방법·요일·시간을 가진다', () => {
  assert.equal(image.isValidImageResponse(waste({ status: 'confirmed', method: '종량제 봉투', days: ['월'], time: '19:00~23:00', zones: [ZONE] })), true)
  assert.equal(image.isValidImageResponse(waste({ status: 'confirmed', method: null })), false)
  assert.equal(image.isValidImageResponse(waste({ status: 'needs_check', zones: [ZONE, ZONE] })), true)
  // 확인 필요 상태에서 확정값처럼 보이는 요일·시간을 주면 거부한다
  assert.equal(image.isValidImageResponse(waste({ status: 'needs_check', method: '종량제 봉투', days: ['월'], zones: [ZONE] })), false)
  assert.equal(image.isValidImageResponse(waste({ status: 'maybe' })), false)
  assert.equal(image.isValidImageResponse(waste({ status: 'needs_check', category: 'bulky' })), false)
})

test('자료 없음·분류 불가는 출처 없이도 받고, 확정 안내는 출처가 필요하다', () => {
  assert.equal(image.isValidImageResponse(waste({ status: 'unavailable' }, [])), true)
  assert.equal(image.isValidImageResponse(waste({ status: 'unclassifiable', category: 'unclassifiable', reason: '대형폐기물로 보여요.' }, [])), true)
  assert.equal(image.isValidImageResponse(waste({ status: 'confirmed', method: '종량제 봉투' }, [])), false)
  assert.equal(image.isValidImageResponse(waste({ status: 'needs_check', zones: [ZONE] }, [])), false)
})

test('이전 형식(상태 없음)은 배출 방법이 있어야 한다', () => {
  const legacy = (method) => ({ ...waste({}), waste: { itemName: '합성 물품', district: '동래구', method, days: [], time: null } })
  assert.equal(image.isValidImageResponse(legacy('종량제 봉투')), true)
  assert.equal(image.isValidImageResponse(legacy(null)), false)
})

test('화면 보관 값은 번호 형식을 가리고 필요한 항목만 둔다', () => {
  const reply = store.toImageReply(waste({
    status: 'needs_check', zones: [{ ...ZONE, method: '문의 010-1234-5678', departmentPhone: '051-000-0000' }],
  }))
  assert.equal(reply.waste.zones[0].method, '문의 [번호 숨김]')
  assert.equal('departmentPhone' in reply.waste.zones[0], false)
  assert.equal(reply.waste.status, 'needs_check')
})

const benefitReply = (fields) => ({
  messageId: 'msg_abc', intent: 'benefit', noEvidence: false, answer: '혜택 원문', conversationId: null,
  sources: [{ title: '합성 혜택', provider: '합성 기관 · 공공데이터포털 DATA-01', url: 'https://www.example.org/svc/y1', baseDate: null }],
  result: { isCityWideFallback: false, items: [{ id: 'y1', title: '합성 혜택', agency: '합성 기관', level: 'district', target: '합성 대상', summary: '합성 내용', applyMethod: '방문', url: 'https://www.example.org/svc/y1', baseDate: null }] },
  ...fields,
})

test('근거 없음 사유는 근거 없음 응답에만 붙는다', () => {
  assert.equal(chat.isValidChatResponse(benefitReply({})), true)
  assert.equal(chat.isValidChatResponse({ ...benefitReply({}), noEvidence: true, answer: null, sources: [], result: null, noEvidenceReason: 'no_source' }), true)
  assert.equal(chat.isValidChatResponse(benefitReply({ noEvidenceReason: 'no_source' })), false)
  assert.equal(chat.isValidChatResponse({ ...benefitReply({}), noEvidence: true, answer: null, sources: [], result: null, noEvidenceReason: 'other' }), false)
})
