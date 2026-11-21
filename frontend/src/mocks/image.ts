import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import type { ImageChatResponse } from '@/api/types'

// ⚠️ 개발용 예시 응답. 올린 사진을 읽거나 분석하지 않는다(이미지 이해는 VLM이 붙는 백엔드 단계의 일).
// 사진은 이 브라우저 안의 MSW까지만 전달되며 외부로 전송되지 않는다. 항상 같은 가상의 안내문 요약을 돌려준다.
// 확인용 키워드(질문 칸): 오류시험 → 503, 지연시험 → 응답 없음, 인식불가 → 인식 실패, 근거없음 → 근거 없음,
// 배출시험 → 배출 안내 유형(구·군이 없으면 되묻기, 있으면 예시 결과), 배출미확인 → 요일·시간을 확인하지 못한 배출 안내.
// 구·군은 요청에 담긴 값을 그대로 되돌릴 뿐 구·군별 배출 정보를 조회하지 않는다.

let seq = 0
const EXAMPLE_NOTE = '개발용 예시 결과예요. 올린 사진을 분석한 내용이 아니에요.'
const base = () => ({ isMock: true as const, messageId: `mock-img-${++seq}`, masked: false })

function buildResponse(query: string, district: string): ImageChatResponse {
  if (query.includes('인식불가') || query.includes('근거없음')) {
    return { ...base(), imageType: 'unknown', noEvidence: true, answer: null, sources: [], notice: null }
  }
  if (query.includes('배출시험') || query.includes('배출미확인')) {
    if (!district) {
      return { ...base(), imageType: 'waste', noEvidence: false, answer: '(예시) 버릴 물건 사진으로 분류된 사진이에요. 배출 방법은 구·군마다 달라서 구·군을 먼저 알려 주세요.', sources: [], notice: null, waste: null, needsDistrict: true }
    }
    const unknownSchedule = query.includes('배출미확인')
    return {
      ...base(), imageType: 'waste', noEvidence: false, answer: `(예시) 배출 안내 유형으로 분류된 사진이에요. ${EXAMPLE_NOTE}`,
      sources: [{ title: '생활쓰레기 배출정보 (연동 예정)', provider: '행정안전부', url: null, baseDate: null }], notice: null,
      waste: {
        itemName: '예시 물품 (실제 인식 결과 아님)', district, method: '예시 배출 방법이 여기에 표시돼요. 실제 배출 방법은 아니에요.',
        days: unknownSchedule ? [] : ['월요일 (예시)', '목요일 (예시)'], time: unknownSchedule ? null : '저녁 시간대 (예시)',
      },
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
  const district = typeof form?.get('district') === 'string' ? (form?.get('district') as string) : ''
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
  return HttpResponse.json(buildResponse(query, district))
})

export const imageHandlers: HttpHandler[] = [image]
