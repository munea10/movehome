import { delay, http, HttpResponse } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import { scenario } from './scenario'

// 개발용 서버 세션 흉내. 조건은 이 탭의 Mock 메모리에만 두며 새로고침하면 사라진다(실제 서버 세션 아님).
// ?mock=session-error(503) | session-expired(조회 시 만료) | session-slow(조회 3초 지연)
let stored: unknown = null
// 실제 서버처럼 세션 공개 식별자를 머리글로 준다(이 탭 Mock 메모리의 가짜 값).
let sessionId: string | null = null
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, '0')).join('')
const ok = (body?: unknown) => {
  const headers = { 'X-MoveHome-Session': sessionId ?? '' }
  return body === undefined ? new HttpResponse(null, { status: 204, headers }) : HttpResponse.json(body, { headers })
}
export const mockSessionId = () => sessionId

const unavailable: ApiErrorBody = { code: 'SERVICE_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
const expired: ApiErrorBody = { code: 'SESSION_EXPIRED', message: '', retryable: false }

async function common(): Promise<Response | null> {
  await delay(scenario() === 'session-slow' ? 3000 : 300)
  if (scenario() === 'session-error') return HttpResponse.json(unavailable, { status: 503 })
  return null
}

export const sessionHandlers = [
  http.get('*/api/session/conditions', async () => {
    const failed = await common()
    if (failed) return failed
    if (scenario() === 'session-expired') {
      stored = null
      const closed = sessionId
      sessionId = null
      return HttpResponse.json(expired, { status: 401, headers: closed ? { 'X-MoveHome-Session-Closed': closed } : {} })
    }
    return ok({ isMock: true, conditions: stored })
  }),
  http.post('*/api/session', async () => {
    const failed = await common()
    if (failed) return failed
    sessionId ??= newId()
    return ok()
  }),
  http.put('*/api/session/conditions', async ({ request }) => {
    const failed = await common()
    if (failed) return failed
    const body: unknown = await request.json().catch(() => null)
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return HttpResponse.json({ code: 'INVALID_INPUT', message: '', retryable: false } satisfies ApiErrorBody, { status: 400 })
    }
    stored = body
    return ok()
  }),
  http.delete('*/api/session/conditions', async () => {
    const failed = await common()
    if (failed) return failed
    stored = null
    return ok()
  }),
  http.delete('*/api/session', async () => {
    const failed = await common()
    if (failed) return failed
    stored = null
    const closed = sessionId
    sessionId = null
    return new HttpResponse(null, { status: 204, headers: closed ? { 'X-MoveHome-Session-Closed': closed } : {} })
  }),
]
