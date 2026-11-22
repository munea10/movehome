import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import { benefitPreview, neighborhoodPreview } from '@/components/home/preview-data'
import { benefitDetails } from './benefit-details'
import { dataSourcePreview } from './data-sources'
import { adminHandlers } from './admin'
import { chatHandlers } from './chat'
import { feedbackHandlers } from './feedback'
import { imageHandlers } from './image'
import { schoolHandlers } from './schools'
import { sessionHandlers } from './session'

// 실제 비즈니스 로직(추천 점수, 혜택 필터링, 의도 분류)은 백엔드 책임이다.
// 여기서는 조건을 해석하지 않고 계약 형식의 고정 예시만 돌려준다. 모든 응답에 isMock: true.

/** 화면 상태 확인용: 주소창에 ?mock=error | empty | slow | fallback | no-location | map-error | compare-missing 를 붙이면 Mock 응답이 달라진다(개발 전용). */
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
  const s = scenario()
  if (s === 'empty') return HttpResponse.json({ ...neighborhoodPreview, neighborhoods: [] })
  if (s === 'no-location') {
    // 역·시설 위치를 모르는 응답(지도에는 표시하지 않고 목록에만 보여 주는지 확인용)
    return HttpResponse.json({
      ...neighborhoodPreview,
      neighborhoods: neighborhoodPreview.neighborhoods.map((n) => ({
        ...n,
        station: n.station && { ...n.station, center: null },
        facilities: n.facilities?.map((f) => ({ ...f, center: null })),
      })),
    })
  }
  return HttpResponse.json(neighborhoodPreview)
})

// 비교는 요청한 동네 ID의 예시 항목을 그대로 돌려준다(평균 실거래가·거리·시설 수 계산은 백엔드 책임).
// ?mock=compare-missing 이면 마지막 동네의 실거래가·역·시설 수 자료가 모두 없는 경우를 돌려준다.
const neighborhoodCompare = http.post('*/api/neighborhoods/compare', async ({ request }) => {
  const failed = await simulate()
  if (failed) return failed
  const body: unknown = await request.json().catch(() => null)
  const ids = typeof body === 'object' && body !== null ? (body as { ids?: unknown }).ids : undefined
  const invalid: ApiErrorBody = { code: 'INVALID_INPUT', message: '', retryable: false }
  if (!Array.isArray(ids) || ids.length < 2 || ids.length > 3 || new Set(ids).size !== ids.length) {
    return HttpResponse.json(invalid, { status: 400 })
  }
  const found = ids.map((id) => neighborhoodPreview.neighborhoods.find((n) => n.id === id))
  if (found.some((n) => !n)) {
    const notFound: ApiErrorBody = { code: 'NOT_FOUND', message: '', retryable: false }
    return HttpResponse.json(notFound, { status: 404 })
  }
  const missing = scenario() === 'compare-missing'
  const items = found.map((n, i) => {
    const { id, name, district, rent, station, facilityCounts, sources } = n!
    return missing && i === found.length - 1
      ? { id, name, district, rent: null, station: null, facilityCounts: null, sources }
      : { id, name, district, rent, station, facilityCounts, sources }
  })
  return HttpResponse.json({ isMock: true, neighborhoods: items })
})

// 혜택 목록은 입력 조건을 해석하지 않고 고정 예시를 돌려준다(자격 판단·필터링은 백엔드 책임).
const benefits = http.post('*/api/benefits', async () => {
  const failed = await simulate()
  if (failed) return failed
  const s = scenario()
  if (s === 'empty') return HttpResponse.json({ ...benefitPreview, items: [] })
  if (s === 'fallback') {
    return HttpResponse.json({
      ...benefitPreview,
      isCityWideFallback: true,
      items: benefitPreview.items.filter((item) => item.level === 'city'),
    })
  }
  return HttpResponse.json(benefitPreview)
})

const benefitDetail = http.get('*/api/benefits/:id', async ({ params }) => {
  const failed = await simulate()
  if (failed) return failed
  const id = String(params.id)
  const detail = Object.hasOwn(benefitDetails, id) ? benefitDetails[id] : undefined
  if (!detail) {
    const body: ApiErrorBody = { code: 'NOT_FOUND', message: '', retryable: false }
    return HttpResponse.json(body, { status: 404 })
  }
  return HttpResponse.json(detail)
})

const dataSources = http.get('*/api/data-sources', async () => {
  const failed = await simulate()
  if (failed) return failed
  return HttpResponse.json(scenario() === 'empty' ? { ...dataSourcePreview, items: [] } : dataSourcePreview)
})

/** 기능별 핸들러 묶음. 새 기능을 연동할 때 여기에 추가한다. */
export const handlerGroups: Record<string, HttpHandler[]> = {
  session: sessionHandlers,
  chat: chatHandlers,
  image: imageHandlers,
  neighborhoods: [neighborhoods, neighborhoodCompare],
  schools: schoolHandlers,
  feedback: feedbackHandlers,
  admin: adminHandlers,
  benefits: [benefits, benefitDetail],
  dataSources: [dataSources],
}
