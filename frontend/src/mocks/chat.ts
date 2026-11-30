import { mockSessionId } from './session'
import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import type { ChatResponse, Intent, Source } from '@/api/types'
import { benefitPreview, neighborhoodPreview } from '@/components/home/preview-data'

// ⚠️ 개발용 예시 응답. 실제 의도 분류·검색·AI 답변이 아니다. 질문을 서버로 보내지 않고 키워드로 화면 상태만 흉내 낸다.
// 의도 분류, 추천, 혜택 필터링은 백엔드 책임이며 이 파일의 로직은 화면 확인용이다.
// 확인용 키워드: 동네/이사할 곳 → neighborhood, 혜택/지원금 → benefit, 학교 → school,
// 맛집/날씨/주식 → other(근거 없음), '근거없음' → settlement 근거 없음, '오류시험' → 503, '지연시험' → 응답 없음.

const EXAMPLE_NOTE = '개발용 예시 답변이에요. 실제 공공 문서를 검색한 결과가 아니며, 실제 서비스에서는 근거 자료와 함께 답해요.'
const GUIDE_ANSWER = {
  neighborhood: '직장 위치, 주거 예산, 선호 시설에 맞는 동네를 찾고 계시군요! 동네 추천 서비스를 이용하시면 실제 전월세 실거래 자료와 교통 정보를 기반으로 맞춤 동네를 추천받을 수 있어요. 생활 조건을 아직 저장하지 않았다면 먼저 입력하도록 안내해 드려요.',
  benefit: '받을 수 있는 공공서비스 혜택을 찾고 계시군요! 지원 혜택 서비스를 이용하시면 거주 지역, 연령대, 가구 형태에 맞는 지원 사업과 신청 방법을 확인할 수 있어요.',
} as const

// 링크는 실제 존재하는 부산시 누리집 첫 화면만 쓴다. 답변의 실제 근거가 아니라 링크 표시 확인용이다.
const MOCK_SOURCES: Source[] = [
  { title: '부산광역시 누리집 (링크 표시 확인용 예시, 이 답변의 근거 아님)', provider: '부산광역시', url: 'https://www.busan.go.kr/', baseDate: null },
  { title: '정착 안내 문서 (연동 예정)', provider: '부산시·구청', url: null, baseDate: null },
]

let seq = 0
const messageId = () => `mock-msg-${++seq}`

function pickIntent(q: string): Intent {
  if (/맛집|날씨|주식|코인/.test(q)) return 'other'
  if (/학교|초등|중학교|고등학교/.test(q)) return 'school'
  if (/혜택|지원금|지원 ?사업/.test(q)) return 'benefit'
  if (/동네|이사할 곳|살 곳/.test(q)) return 'neighborhood'
  return 'settlement'
}

function buildResponse(query: string): ChatResponse {
  const intent = pickIntent(query)
  const base = { isMock: true as const, messageId: messageId() }
  if (intent === 'other' || query.includes('근거없음')) {
    return { ...base, intent, noEvidence: true, answer: null, sources: [], result: null }
  }
  const grounded = { ...base, noEvidence: false as const, sources: MOCK_SOURCES }
  // 실제 서버와 같은 화면 안내(문구는 백엔드 app/chat.py GUIDE_ANSWER와 같다). 특정 동 이름·혜택 세부 질문만 예시 결과로 답한다.
  const guide = { ...base, noEvidence: false as const, sources: [], result: null }
  switch (intent) {
    case 'neighborhood':
      if (!/[가-힣]+\d*동(?!네)/.test(query)) return { ...guide, intent, guide: 'neighborhoods', answer: GUIDE_ANSWER.neighborhood }
      return { ...grounded, intent, answer: `(예시) 동네 추천 의도로 분류된 질문이에요. ${EXAMPLE_NOTE}`, result: { neighborhoods: neighborhoodPreview.neighborhoods } }
    case 'benefit':
      if (!/신청|기한|마감|언제까지|서류|준비물|자격|얼마|금액|문의|연락처|전화|[가-힣]+구|\d+\s*(세|살)/.test(query)) {
        return { ...guide, intent, guide: 'benefits', answer: GUIDE_ANSWER.benefit }
      }
      return { ...grounded, intent, answer: `(예시) 혜택 조회 의도로 분류된 질문이에요. ${EXAMPLE_NOTE}`, result: { items: benefitPreview.items, isCityWideFallback: false } }
    case 'school':
      return { ...grounded, intent, answer: `(예시) 학교 조회 의도로 분류된 질문이에요. ${EXAMPLE_NOTE}`, result: { schools: [] } }
    default:
      return { ...grounded, intent: 'settlement', answer: `(예시) 정착 상담 답변이 여기에 표시돼요. ${EXAMPLE_NOTE}`, result: null }
  }
}

const chat = http.post('*/api/chat', async ({ request }) => {
  const body = (await request.json().catch(() => null)) as { query?: unknown; conversationId?: unknown } | null
  const query = typeof body?.query === 'string' ? body.query : ''
  if (query.includes('지연시험')) await delay('infinite') // 프론트 요청 제한 시간 확인용
  await delay(700)
  if (query.trim().length === 0 || query.length > 500) {
    const err: ApiErrorBody = { code: 'INVALID_INPUT', message: '질문은 1~500자로 입력해 주세요.', retryable: false }
    return HttpResponse.json(err, { status: 400 })
  }
  if (query.includes('오류시험')) {
    const err: ApiErrorBody = { code: 'AI_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
    return HttpResponse.json(err, { status: 503 })
  }
  // 실제 서버처럼 대화 식별자를 돌려준다(새 대화면 새로 만든다).
  const conversationId = typeof body?.conversationId === 'string' ? body.conversationId : `mock_${crypto.randomUUID().replaceAll('-', '')}`
  return HttpResponse.json({ ...buildResponse(query), conversationId }, { headers: { 'X-MoveHome-Session': mockSessionId() ?? '' } })
})

const reset = http.post('*/api/chat/conversation/reset', () => new HttpResponse(null, { status: 204, headers: { 'X-MoveHome-Session': mockSessionId() ?? '' } }))

export const chatHandlers: HttpHandler[] = [chat, reset]
