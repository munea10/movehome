import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import type { SchoolItem, SchoolRadius, SchoolSearchResponse } from '@/api/types'

// ⚠️ 개발용 예시 응답. 입력한 동네·주소를 좌표로 바꾸거나 실제 학교를 검색하지 않는다(주소 좌표 변환·반경 검색·NEIS 데이터는 백엔드 단계의 일).
// 학교 이름·주소·거리·좌표는 화면 확인용으로 임의 작성했고 실제 학교가 아니다. 입력은 이 브라우저 안의 MSW까지만 전달된다.
// 확인용 키워드(입력 칸): 주소없음 → 위치를 찾지 못함, 학교없음 → 2km 결과 없음(5km로 넓히면 결과 있음),
// 완전없음 → 5km에서도 결과 없음, 위치없음 → 좌표를 모르는 학교 포함, 오류시험 → 503, 지연시험 → 응답 없음.
// 그 밖의 입력은 항상 같은 고정 예시 목록을 돌려준다.

const CENTER = { lat: 35.153, lng: 129.065 }
const SOURCES: SchoolSearchResponse['sources'] = [
  { title: '학교 기본정보 (연동 예정)', provider: '교육부 NEIS', url: null, baseDate: null },
  { title: '주소·위치 검색 (연동 예정)', provider: '카카오', url: null, baseDate: null },
]

const school = (id: string, name: string, level: SchoolItem['level'], extra: Partial<SchoolItem>): SchoolItem => ({
  id, name, level, address: `부산광역시 예시구 예시로 ${id.slice(-1)}길 (예시 주소)`,
  establishmentType: '공립', coeducation: '남녀공학', website: 'https://example.com', distanceM: null,
  center: null, ...extra,
})

const NEAR: SchoolItem[] = [
  school('mock-s1', '예시초등학교 A', 'elementary', { distanceM: 340, center: { lat: 35.1549, lng: 129.0668 } }),
  school('mock-s2', '예시초등학교 B', 'elementary', { distanceM: 620, establishmentType: '사립', center: { lat: 35.1508, lng: 129.0622 } }),
  school('mock-s3', '예시중학교 A', 'middle', { distanceM: 880, center: { lat: 35.1566, lng: 129.0605 } }),
  school('mock-s4', '예시초등학교 C', 'elementary', { distanceM: 1240, website: null, center: { lat: 35.1481, lng: 129.0701 } }),
  school('mock-s5', '예시중학교 B', 'middle', { distanceM: 1650, coeducation: '여학교', center: { lat: 35.1602, lng: 129.0731 } }),
  school('mock-s6', '예시고등학교 A', 'high', { distanceM: 1920, establishmentType: null, coeducation: null, center: { lat: 35.1456, lng: 129.0574 } }),
]
// 위치를 모르는 학교는 지도에 표시하지 않고 목록에만 보여 주는지 확인하는 예시
const NO_LOCATION: SchoolItem[] = NEAR.map((s, i) => (i === 1 || i === 4 ? { ...s, center: null } : s))
const FAR: SchoolItem[] = [
  school('mock-s7', '예시초등학교 D', 'elementary', { distanceM: 2480, center: { lat: 35.1752, lng: 129.0902 } }),
  school('mock-s8', '예시중학교 C', 'middle', { distanceM: 3310, center: { lat: 35.1271, lng: 129.0412 } }),
  school('mock-s9', '예시고등학교 B', 'high', { distanceM: 4620, center: { lat: 35.1954, lng: 129.0122 } }),
]

function buildResponse(query: string, radiusM: SchoolRadius): SchoolSearchResponse {
  const base = { isMock: true as const, radiusM, sources: SOURCES }
  if (query.includes('주소없음')) return { ...base, locationFound: false, location: null, schools: [] }
  const location = { label: query, center: query.includes('위치없음') ? null : CENTER }
  let schools = NEAR
  if (query.includes('완전없음')) schools = []
  else if (query.includes('학교없음')) schools = radiusM === 5000 ? FAR : []
  else if (query.includes('위치없음')) schools = NO_LOCATION
  return { ...base, locationFound: true, location, schools: schools.filter((s) => s.distanceM === null || s.distanceM <= radiusM) }
}

const search = http.post('*/api/schools/search', async ({ request }) => {
  const body: unknown = await request.json().catch(() => null)
  const { query, radiusM } = (typeof body === 'object' && body !== null ? body : {}) as { query?: unknown; radiusM?: unknown }
  if (typeof query === 'string' && query.includes('지연시험')) await delay('infinite') // 프론트 요청 제한 시간 확인용
  await delay(600)
  if (typeof query !== 'string' || !query.trim() || (radiusM !== 2000 && radiusM !== 5000)) {
    const err: ApiErrorBody = { code: 'INVALID_INPUT', message: '', retryable: false }
    return HttpResponse.json(err, { status: 400 })
  }
  if (query.includes('오류시험')) {
    const err: ApiErrorBody = { code: 'AI_UNAVAILABLE', message: '개발용 Mock 오류 응답이에요.', retryable: true }
    return HttpResponse.json(err, { status: 503 })
  }
  return HttpResponse.json(buildResponse(query, radiusM))
})

export const schoolHandlers: HttpHandler[] = [search]
