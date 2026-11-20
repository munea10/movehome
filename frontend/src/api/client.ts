// 공통 요청 함수. 실제 FastAPI 연결 시 VITE_API_BASE_URL만 지정하면 된다.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? ''

/** VITE_USE_MOCK=false 로 실행하면 실제 API를 호출한다(기본값: Mock). */
export const USE_MOCK = import.meta.env.VITE_USE_MOCK !== 'false'

export class ApiError extends Error {
  status: number
  code: string
  retryable: boolean
  constructor(status: number, code: string, message: string, retryable = false) {
    super(message)
    this.status = status
    this.code = code
    this.retryable = retryable
  }
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { credentials: 'include', signal })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(res.status, body.code ?? 'UNKNOWN', body.message ?? '요청을 처리하지 못했어요.', body.retryable)
  }
  return res.json() as Promise<T>
}

export const mockDelay = (ms = 600) => new Promise((r) => setTimeout(r, ms))
