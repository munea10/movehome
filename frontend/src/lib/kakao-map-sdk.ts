/**
 * 카카오맵 JavaScript SDK 로더(DATA-06, FR-008·016). 지도 화면 연결 전의 기반만 둔다.
 *
 * - JavaScript 키(VITE_KAKAO_MAP_JS_KEY)만 쓴다. 이 키는 브라우저에 노출되며, 카카오 개발자 콘솔의
 *   [앱] > [플랫폼 키] > [JavaScript 키] > JavaScript SDK 도메인에 등록한 도메인에서만 동작한다.
 * - REST API 키는 서버 전용이다(주소 변환·장소 검색은 백엔드 MapService가 한다). 여기에 넣지 않는다.
 * - 키가 없거나 불러오기에 실패하면 예외(KakaoSdkError)로 끝나며, 화면은 MapUnavailable로 목록을 유지한다(NFR-002).
 * - 카카오 결과는 카카오맵 위에만 표시한다(다른 지도·예시 지도에 카카오 좌표를 그리지 않는다).
 */
export const KAKAO_SDK_URL = 'https://dapi.kakao.com/v2/maps/sdk.js'
export const KAKAO_SDK_TIMEOUT_MS = 10_000

export type KakaoSdkFailure = 'not-configured' | 'timeout' | 'failed'

export class KakaoSdkError extends Error {
  readonly reason: KakaoSdkFailure
  constructor(reason: KakaoSdkFailure) {
    super(`KAKAO_SDK_${reason.toUpperCase().replace('-', '_')}`) // 키·주소를 메시지에 넣지 않는다.
    this.reason = reason
  }
}

/** SDK가 window.kakao.maps에 두는 객체 중 로더가 확인하는 부분만 적는다(지도 컴포넌트 연결 때 필요한 타입을 늘린다). */
export type KakaoMaps = { load: (callback: () => void) => void; LatLng: unknown; Map: unknown }
type KakaoWindow = { kakao?: { maps?: Partial<KakaoMaps> } }

type LoaderEnv = {
  /** 테스트에서 바꿔 넣는다. 기본은 브라우저의 document·window */
  doc?: Document
  win?: KakaoWindow
  timeoutMs?: number
  appKey?: string | null
}

/** 설정된 JavaScript 키. 형식이 이상하면(공백·특수 문자) 쓰지 않는다. */
export function kakaoMapKey(raw: unknown = import.meta.env.VITE_KAKAO_MAP_JS_KEY): string | null {
  const key = typeof raw === 'string' ? raw.trim() : ''
  return /^[A-Za-z0-9]{16,64}$/.test(key) ? key : null
}

const ready = (win: KakaoWindow): KakaoMaps | null => {
  const maps = win.kakao?.maps
  return maps && typeof maps.load === 'function' && maps.LatLng && maps.Map ? (maps as KakaoMaps) : null
}

let pending: Promise<KakaoMaps> | null = null

/** SDK를 한 번만 불러온다. 실패하면 다음 호출에서 다시 시도할 수 있다. */
export function loadKakaoMapSdk(env: LoaderEnv = {}): Promise<KakaoMaps> {
  const win = env.win ?? (globalThis as unknown as KakaoWindow)
  const loaded = ready(win)
  if (loaded) return Promise.resolve(loaded)
  const appKey = env.appKey === undefined ? kakaoMapKey() : kakaoMapKey(env.appKey)
  if (!appKey) return Promise.reject(new KakaoSdkError('not-configured'))
  if (pending) return pending

  const doc = env.doc ?? document
  pending = new Promise<KakaoMaps>((resolve, reject) => {
    const script = doc.createElement('script')
    // autoload=false: 스크립트를 받은 뒤 kakao.maps.load로 초기화가 끝난 시점을 기다린다.
    script.src = `${KAKAO_SDK_URL}?appkey=${encodeURIComponent(appKey)}&autoload=false`
    script.async = true
    let settled = false
    const fail = (reason: KakaoSdkFailure) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      script.remove()
      pending = null
      reject(new KakaoSdkError(reason))
    }
    const timer = setTimeout(() => fail('timeout'), env.timeoutMs ?? KAKAO_SDK_TIMEOUT_MS)
    script.onerror = () => fail('failed')
    script.onload = () => {
      const maps = win.kakao?.maps
      if (!maps || typeof maps.load !== 'function') return fail('failed')
      maps.load(() => {
        const result = ready(win)
        if (!result) return fail('failed')
        if (settled) return
        settled = true
        clearTimeout(timer)
        resolve(result)
      })
    }
    doc.head.appendChild(script)
  })
  return pending
}

/** 테스트 전용: 진행 중인 불러오기 상태를 지운다. */
export function resetKakaoMapSdkForTest() {
  pending = null
}
