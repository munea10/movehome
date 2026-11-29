import { handleServerExpiry, noteGeneration, noteResponseSession, sessionMark } from '@/lib/session'
import { ApiError, fallbackMessage, toApiErrorCode } from './errors'

export { ApiError } from './errors'

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? ''

// 백엔드의 외부 API 재시도(NFR-002·AI-REQ-02)와 별개인 프론트 요청 제한 시간.
export const SESSION_HEADER = 'X-MoveHome-Session'
export const CLOSED_HEADER = 'X-MoveHome-Session-Closed'
/** 초기화 세대(C2 5차, 공개 값). 요청에는 이 탭의 세대, 응답에는 지금 세대 */
export const GENERATION_HEADER = 'X-MoveHome-Generation'
export const GENERATION_RESET_HEADER = 'X-MoveHome-Generation-Reset'

export const REQUEST_TIMEOUT_MS = { default: 15_000, text: 35_000, image: 45_000 } as const

export type RequestOptions = {
  signal?: AbortSignal
  timeoutMs?: number
  /** 성공 응답의 머리글을 읽는다(세션 종료 때 끝난 세션 식별자 등) */
  onHeaders?: (headers: Headers) => void
  /** 추가 요청 머리글(세션 시작 값 등, 개인정보 없음) */
  headers?: Record<string, string>
}

type JsonOptions = RequestOptions & {
  validate?: (body: unknown) => boolean
  responseType?: 'json'
}

type NoContentOptions = RequestOptions & { responseType: 'no-content' }
type Body = { json: unknown } | { form: FormData } | undefined

let mockReady: Promise<void> | undefined

async function waitForMocking(signal: AbortSignal) {
  signal.throwIfAborted()
  mockReady ??= import('../mocks')
    .then(({ enableMocking }) => enableMocking())
    .catch(() => {
      // 이 페이지에서 초기화 실패를 유지해 후속 요청도 네트워크에 보내지 않는다.
      throw new ApiError(0, 'MOCK_UNAVAILABLE', fallbackMessage('MOCK_UNAVAILABLE'))
    })

  const ready = mockReady
  let abort: () => void = () => {}
  try {
    await new Promise<void>((resolve, reject) => {
      abort = () => reject(signal.reason)
      signal.addEventListener('abort', abort, { once: true })
      ready.then(resolve, reject)
    })
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

function invalidResponse(status: number) {
  return new ApiError(status, 'INVALID_RESPONSE', fallbackMessage('INVALID_RESPONSE'))
}

function readJson(response: Response, text: string): unknown {
  const mediaType = response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()
  if (mediaType !== 'application/json' && !mediaType?.endsWith('+json')) {
    throw invalidResponse(response.status)
  }
  try {
    const payload: unknown = JSON.parse(text)
    if (payload !== null) return payload
  } catch {
    // HTML, 빈 본문, 깨진 JSON 등은 응답 형식 오류로 처리한다.
  }
  throw invalidResponse(response.status)
}

async function request(
  method: 'GET' | 'POST' | 'PUT' | 'DELETE',
  path: string,
  body: Body,
  opts: JsonOptions | NoContentOptions = {},
): Promise<unknown> {
  const sent = sessionMark()
  const timeout = AbortSignal.timeout(opts.timeoutMs ?? REQUEST_TIMEOUT_MS.default)
  const signal = opts.signal ? AbortSignal.any([opts.signal, timeout]) : timeout

  // no-store: 멈춘 조회가 HTTP 캐시 잠금으로 같은 주소의 저장(다른 탭 포함)을 막지 않게 하고, 세션 응답을 캐시에 남기지 않는다.
  const init: RequestInit = { method, credentials: 'include', cache: 'no-store', signal }
  const headers: Record<string, string> = {}
  // 이 탭이 묶인 세션을 밝혀, 그 세션이 끝났으면 서버가 다른 세션에 쓰지 않게 한다(공개 식별자, 토큰 아님).
  if (sent.session) headers[SESSION_HEADER] = sent.session
  if (sent.tabGeneration) headers[GENERATION_HEADER] = sent.tabGeneration
  else if (method === 'GET' && path === '/api/session/conditions') headers[GENERATION_HEADER] = 'none'
  Object.assign(headers, opts.headers)
  if (body && 'json' in body) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(body.json)
  } else if (body && 'form' in body) {
    init.body = body.form // multipart boundary는 브라우저가 지정한다.
  }
  if (Object.keys(headers).length) init.headers = headers

  let response: Response | undefined
  let text: string
  try {
    if (import.meta.env.VITE_USE_MOCK !== 'false') await waitForMocking(signal)
    signal.throwIfAborted()
    response = await fetch(`${API_BASE}${path}`, init)
    text = await response.text()
    signal.throwIfAborted()
  } catch (error) {
    const status = response?.status ?? 0
    if (timeout.aborted && signal.reason === timeout.reason) {
      throw new ApiError(status, 'CLIENT_TIMEOUT', fallbackMessage('CLIENT_TIMEOUT'), true)
    }
    if (signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
      throw new ApiError(status, 'ABORTED', fallbackMessage('ABORTED'))
    }
    if (error instanceof ApiError) throw error
    throw new ApiError(status, 'NETWORK_ERROR', fallbackMessage('NETWORK_ERROR'), true)
  }

  // 세대가 초기화 전 것이면 이 탭의 데이터를 먼저 지운다(성공·실패 응답 모두). 그 뒤의 처리는 이전 세대의 늦은 응답으로 다룬다.
  noteGeneration(sent, response.headers.get(GENERATION_HEADER), response.headers.get(GENERATION_RESET_HEADER) === '1')
  if (response.ok) {
    const closedOnSuccess = (response.headers.get(CLOSED_HEADER) ?? '').split(',').map((id) => id.trim()).filter(Boolean)
    noteResponseSession(sent, response.headers.get(SESSION_HEADER) || null, closedOnSuccess)
    opts.onHeaders?.(response.headers)
  }
  if (response.ok && opts.responseType === 'no-content') {
    if (response.status === 204) return undefined
    throw invalidResponse(response.status)
  }

  const payload = readJson(response, text)
  if (!response.ok) {
    if (typeof payload !== 'object' || payload === null || Array.isArray(payload)) {
      throw invalidResponse(response.status)
    }
    const { code, message, retryable } = payload as Record<string, unknown>
    const errorCode = toApiErrorCode(code)
    // 만료는 어느 API에서 알게 되든 공통으로 처리한다. 이전 세션에서 보낸 요청의 늦은 응답이면 취소된 요청으로 본다.
    const closed = (response.headers.get(CLOSED_HEADER) ?? '').split(',').map((id) => id.trim()).filter(Boolean)
    if (errorCode === 'SESSION_EXPIRED' && !(await handleServerExpiry(sent, closed))) {
      throw new ApiError(response.status, 'ABORTED', fallbackMessage('ABORTED'))
    }
    throw new ApiError(
      response.status,
      errorCode,
      typeof message === 'string' && message.trim() ? message : fallbackMessage(errorCode),
      retryable === true,
    )
  }
  if (opts.responseType !== 'no-content' && opts.validate && !opts.validate(payload)) {
    throw invalidResponse(response.status)
  }
  return payload
}

export const apiGet = <T>(path: string, opts?: JsonOptions) =>
  request('GET', path, undefined, opts) as Promise<T>

export const apiPost = <T>(path: string, json: unknown, opts?: JsonOptions) =>
  request('POST', path, { json }, opts) as Promise<T>

export function apiPut(path: string, json: unknown, opts: NoContentOptions): Promise<void>
export function apiPut<T>(path: string, json: unknown, opts?: JsonOptions): Promise<T>
export function apiPut(path: string, json: unknown, opts?: JsonOptions | NoContentOptions): Promise<unknown> {
  return request('PUT', path, { json }, opts)
}

/** 본문 없이 보내고 204 응답만 성공으로 보는 요청 */
export const apiPostEmpty = (path: string, opts?: RequestOptions): Promise<void> =>
  request('POST', path, undefined, { ...opts, responseType: 'no-content' }) as Promise<void>

/** JSON 본문을 보내고 204 응답만 성공으로 보는 요청 */
export const apiPostNoContent = (path: string, json: unknown, opts?: RequestOptions): Promise<void> =>
  request('POST', path, { json }, { ...opts, responseType: 'no-content' }) as Promise<void>

/** 본문 없는 204 응답만 성공으로 보는 삭제 요청 */
export const apiDelete = (path: string, opts?: RequestOptions): Promise<void> =>
  request('DELETE', path, undefined, { ...opts, responseType: 'no-content' }) as Promise<void>

export const apiPostForm =<T>(path: string, form: FormData, opts?: JsonOptions) =>
  request('POST', path, { form }, { ...opts, timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.image }) as Promise<T>

/** 비민감 검색 파라미터용. 생활 조건은 POST 본문으로 전송한다. */
export function qs(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value))
  }
  return search.size ? `?${search.toString()}` : ''
}
