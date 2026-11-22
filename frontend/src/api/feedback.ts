import { apiPost, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'
import { isRecord } from './validators'
import type { FeedbackRequest, FeedbackResponse } from './types'

// 답변 피드백(FR-019). 본문은 답변 ID와 도움 여부뿐이다. 저장·중복 처리 정책은 백엔드·DB 단계에서 합의한다.

/** 요청에 쓸 수 있는 답변 ID 형식. 이 형식이 아니면 피드백 버튼을 보여 주지 않는다. */
export const isFeedbackId = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,100}$/.test(value)

/** Mock 모드는 isMock: true만, 실제 모드는 Mock 표시가 없는 응답만 받는다. 저장되지 않았다면(saved: false) 접수로 보지 않는다. */
function isValidFeedback(body: unknown): boolean {
  const mock = isMockEnabledFor('feedback')
  return isRecord(body) && body.saved === true && (mock ? body.isMock === true : body.isMock === undefined || body.isMock === false)
}

export const sendFeedback = (input: FeedbackRequest, opts?: RequestOptions) =>
  // 허용한 두 필드만 복사해서 보낸다.
  apiPost<FeedbackResponse>('/api/feedback', { messageId: input.messageId, helpful: input.helpful }, { ...opts, validate: isValidFeedback })
