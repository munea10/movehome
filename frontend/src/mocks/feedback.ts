import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import { scenario } from './scenario'

// ⚠️ 개발용 예시 응답. 피드백을 저장하지 않는다(실제 저장·중복 처리는 백엔드·DB 단계의 일).
// 계약대로 본문이 { messageId, helpful } 두 필드뿐일 때만 접수한다. 다른 필드가 있으면 400으로 거부해 개인정보 포함을 막는다.
// 화면 확인용: ?mock=feedback-error → 503(재시도 가능), ?mock=feedback-invalid → 400, ?mock=feedback-slow → 응답 없음.

const feedback = http.post('*/api/feedback', async ({ request }) => {
  const s = scenario()
  if (s === 'feedback-slow') await delay('infinite')
  await delay(500)
  const body: unknown = await request.json().catch(() => null)
  const keys = typeof body === 'object' && body !== null ? Object.keys(body).sort().join(',') : ''
  const { messageId, helpful } = (body ?? {}) as { messageId?: unknown; helpful?: unknown }
  if (s === 'feedback-invalid' || keys !== 'helpful,messageId' || typeof messageId !== 'string' || typeof helpful !== 'boolean') {
    const err: ApiErrorBody = { code: 'INVALID_INPUT', message: '', retryable: false }
    return HttpResponse.json(err, { status: 400 })
  }
  if (s === 'feedback-error') {
    const err: ApiErrorBody = { code: 'AI_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
    return HttpResponse.json(err, { status: 503 })
  }
  return HttpResponse.json({ isMock: true, saved: true })
})

export const feedbackHandlers: HttpHandler[] = [feedback]
