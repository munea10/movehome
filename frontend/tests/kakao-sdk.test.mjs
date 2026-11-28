// 카카오맵 JavaScript SDK 로더 테스트(DATA-06). 실행: node --test tests/kakao-sdk.test.mjs
// - 실제 카카오 스크립트를 받지 않는다. 가짜 document·window로 스크립트 태그와 kakao.maps.load 흐름만 확인한다. 키는 합성 값이다.
import assert from 'node:assert/strict'
import { after, before, beforeEach, test } from 'node:test'
import { createServer } from 'vite'

const KEY = 'synthJsKey0123456789abcdef'
let vite
let sdk

before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  sdk = await vite.ssrLoadModule('/src/lib/kakao-map-sdk.ts')
})
after(async () => { await vite?.close() })
beforeEach(() => sdk.resetKakaoMapSdkForTest())

function fakeEnv() {
  const scripts = []
  const win = {}
  const doc = {
    createElement: () => ({ removed: false, remove() { this.removed = true } }),
    head: { appendChild: (script) => scripts.push(script) },
  }
  const sdkArrives = () => {
    win.kakao = { maps: { load: (callback) => { win.kakao.maps.LatLng = function LatLng() {}; win.kakao.maps.Map = function Map() {}; callback() } } }
    scripts.at(-1).onload()
  }
  return { scripts, win, doc, sdkArrives }
}

test('키 형식 확인: 공백·특수 문자·짧은 값은 쓰지 않는다', () => {
  assert.equal(sdk.kakaoMapKey(` ${KEY} `), KEY)
  for (const bad of ['', '   ', 'short', 'has space 0123456789', 'KakaoAK 0123456789abcdef', '<script>0123456789', null, 123]) assert.equal(sdk.kakaoMapKey(bad), null)
})

test('키가 없으면 스크립트를 넣지 않고 not-configured로 실패한다', async () => {
  const env = fakeEnv()
  await assert.rejects(sdk.loadKakaoMapSdk({ ...env, appKey: '' }), (err) => err instanceof sdk.KakaoSdkError && err.reason === 'not-configured')
  assert.equal(env.scripts.length, 0)
})

test('autoload=false로 한 번만 불러오고 kakao.maps.load 뒤에 끝난다', async () => {
  const env = fakeEnv()
  const first = sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  const second = sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  assert.equal(first, second)
  assert.equal(env.scripts.length, 1)
  const url = new URL(env.scripts[0].src)
  assert.equal(`${url.origin}${url.pathname}`, 'https://dapi.kakao.com/v2/maps/sdk.js')
  assert.equal(url.searchParams.get('appkey'), KEY)
  assert.equal(url.searchParams.get('autoload'), 'false')
  assert.equal(env.scripts[0].async, true)
  env.sdkArrives()
  const maps = await first
  assert.equal(typeof maps.LatLng, 'function')
  // 이미 불러온 뒤에는 새 스크립트를 넣지 않는다.
  await sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  assert.equal(env.scripts.length, 1)
})

test('스크립트 오류는 failed, 다시 시도하면 새로 불러온다', async () => {
  const env = fakeEnv()
  const first = sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  env.scripts[0].onerror()
  await assert.rejects(first, (err) => err.reason === 'failed' && !String(err.message).includes(KEY))
  assert.equal(env.scripts[0].removed, true)
  const retry = sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  assert.equal(env.scripts.length, 2)
  env.sdkArrives()
  await retry
})

test('응답이 없으면 timeout으로 실패한다', async () => {
  const env = fakeEnv()
  await assert.rejects(sdk.loadKakaoMapSdk({ ...env, appKey: KEY, timeoutMs: 20 }), (err) => err.reason === 'timeout')
  assert.equal(env.scripts[0].removed, true)
})

test('스크립트는 받았지만 kakao.maps가 없으면(도메인 미등록 등) failed', async () => {
  const env = fakeEnv()
  const loading = sdk.loadKakaoMapSdk({ ...env, appKey: KEY })
  env.scripts[0].onload()
  await assert.rejects(loading, (err) => err.reason === 'failed')
})
