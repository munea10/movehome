import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import { benefitPreview, neighborhoodPreview } from '@/components/home/preview-data'
import { chatHandlers } from './chat'

// 실제 비즈니스 로직(추천 점수, 혜택 필터링, 의도 분류)은 백엔드 책임이다.
// 여기서는 조건을 해석하지 않고 계약 형식의 고정 예시만 돌려준다. 모든 응답에 isMock: true.

/** 화면 상태 확인용: 주소창에 ?mock=error | empty | slow 를 붙이면 Mock 응답이 달라진다(개발 전용). */
function scenario() {
  return new URLSearchParams(window.location.search).get('mock')
}

async function simulate(): Promise<Response | null> {
  const s = scenario()
  if (s === 'slow') await delay('infinite') // 프론트 요청 제한 시간 동작 확인용
  await delay(600)
  if (s === 'error') {
    const body: ApiErrorBody = { code: 'AI_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
    return HttpResponse.json(body, { status: 503 })
  }
  return null
}

const neighborhoods = http.post('*/api/neighborhoods/recommend', async () => {
  const failed = await simulate()
  if (failed) return failed
  return HttpResponse.json(scenario() === 'empty' ? { ...neighborhoodPreview, neighborhoods: [] } : neighborhoodPreview)
})

const benefits = http.post('*/api/benefits', async () => {
  const failed = await simulate()
  if (failed) return failed
  return HttpResponse.json(scenario() === 'empty' ? { ...benefitPreview, items: [] } : benefitPreview)
})

/** 기능별 핸들러 묶음. 새 기능을 연동할 때 여기에 추가한다. */
export const handlerGroups: Record<string, HttpHandler[]> = {
  chat: chatHandlers,
  neighborhoods: [neighborhoods],
  benefits: [benefits],
}
