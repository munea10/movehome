import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import type { ImageChatResponse } from '@/api/types'

// ⚠️ 개발용 예시 응답. 올린 사진을 읽거나 분석하지 않는다(이미지 이해는 VLM이 붙는 백엔드 단계의 일).
// 사진은 이 브라우저 안의 MSW까지만 전달되며 외부로 전송되지 않는다. 항상 같은 가상의 안내문 요약을 돌려준다.
// 확인용 키워드(질문 칸): 오류시험 → 503, 지연시험 → 응답 없음, 인식불가 → 인식 실패, 배출시험 → 배출 안내 유형, 근거없음 → 근거 없음.

let seq = 0
const EXAMPLE_NOTE = '개발용 예시 결과예요. 올린 사진을 분석한 내용이 아니에요.'
const base = () => ({ isMock: true as const, messageId: `mock-img-${++seq}`, masked: false })

function buildResponse(query: string): ImageChatResponse {
  if (query.includes('인식불가') || query.includes('근거없음')) {
    return { ...base(), imageType: 'unknown', noEvidence: true, answer: null, sources: [], notice: null }
  }
  if (query.includes('배출시험')) {
    return {
      ...base(), imageType: 'waste', noEvidence: false, answer: `(예시) 배출 안내 유형으로 분류된 사진이에요. ${EXAMPLE_NOTE}`,
      sources: [{ title: '배출 정보 (연동 예정)', provider: '행정안전부', url: null, baseDate: null }], notice: null,
      waste: { itemName: '예시 물품', district: '예시', method: '예시 배출 방법', days: [], time: null },
    }
  }
  return {
    ...base(), imageType: 'notice', noEvidence: false, answer: `(예시) 안내문으로 분류된 사진이에요. ${EXAMPLE_NOTE}`,
    sources: [],
    notice: {
      title: '예시 안내문 제목',
      summary: '안내문의 핵심 내용이 여기에 요약돼요. 실제 서비스에서는 사진 속 문장을 읽어 정리해요.',
      deadline: null, // 기한을 확인하지 못한 경우를 보여 주는 예시
      items: ['예시 준비물 1', '예시 준비물 2'],
    },
  }
}

const image = http.post('*/api/chat/image', async ({ request }) => {
  const form = await request.formData().catch(() => null)
  const file = form?.get('image')
  const query = typeof form?.get('query') === 'string' ? (form?.get('query') as string) : ''
  if (query.includes('지연시험')) await delay('infinite') // 프론트 요청 제한 시간 확인용
  await delay(900)
  if (!(file instanceof Blob) || file.size === 0) {
    const err: ApiErrorBody = { code: 'INVALID_INPUT', message: '사진 1장이 필요해요.', retryable: false }
    return HttpResponse.json(err, { status: 400 })
  }
  if (query.includes('오류시험')) {
    const err: ApiErrorBody = { code: 'AI_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
    return HttpResponse.json(err, { status: 503 })
  }
  return HttpResponse.json(buildResponse(query))
})

export const imageHandlers: HttpHandler[] = [image]
