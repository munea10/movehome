import type { BenefitListResponse, RecommendResponse } from '@/api/types'

// ⚠️ 개발용 예시 데이터. 실제 공공데이터·실거래가·혜택 정보가 아니다.
// 동 이름만 실제 지명이고, 좌표·수치·혜택명·추천 이유는 화면 확인용으로 임의 작성했다.
const PENDING_SOURCES = {
  rent: { title: '아파트 전월세 실거래가 (연동 예정)', provider: '국토교통부', url: null, baseDate: null },
  station: { title: '도시철도 역정보 (연동 예정)', provider: '부산교통공사', url: null, baseDate: null },
}
const sources = [PENDING_SOURCES.rent, PENDING_SOURCES.station]

const neighborhoods: RecommendResponse['neighborhoods'] = [
  {
    id: 'mock-jeonpo',
    rank: 1,
    name: '전포동',
    district: '부산진구',
    center: { lat: 35.153, lng: 129.065 },
    reason: '예산 범위 안이고 출근역과 가까운 역세권이에요.',
    rent: { avgMonthly: 48, avgDeposit: 1000 },
    station: { name: '전포역', line: '2호선', distanceM: 420, center: { lat: 35.1535, lng: 129.0655 } },
    facilityCounts: { 'subway-area': 2, mart: 4 },
    facilities: [
      { code: 'mart', name: '대형마트 (예시 위치)', distanceM: 650, center: { lat: 35.1512, lng: 129.0689 } },
      { code: 'mart', name: '대형마트 (예시 위치 2)', distanceM: 900, center: { lat: 35.1561, lng: 129.0612 } },
    ],
    sources,
  },
  {
    id: 'mock-yeonsan',
    rank: 2,
    name: '연산동',
    district: '연제구',
    center: { lat: 35.186, lng: 129.081 },
    reason: '환승역 주변으로 생활시설이 모여 있어요.',
    rent: { avgMonthly: 42, avgDeposit: 800 },
    station: { name: '연산역', line: '1·3호선', distanceM: 610, center: { lat: 35.1865, lng: 129.0815 } },
    facilityCounts: { 'subway-area': 3, mart: 5 },
    facilities: [
      { code: 'mart', name: '대형마트 (예시 위치)', distanceM: 520, center: { lat: 35.1892, lng: 129.0781 } },
    ],
    sources,
  },
  {
    id: 'mock-daeyeon',
    rank: 3,
    name: '대연동',
    district: '남구',
    center: { lat: 35.137, lng: 129.09 },
    reason: '공원이 가깝고 대학가 생활권이에요.',
    rent: null, // 실거래 자료 없음 케이스
    station: { name: '대연역', line: '2호선', distanceM: 750, center: { lat: 35.1366, lng: 129.0905 } },
    facilityCounts: { park: 2, mart: 2 },
    facilities: [
      { code: 'park', name: '공원 (예시 위치)', distanceM: 300, center: { lat: 35.1391, lng: 129.0873 } },
      { code: 'mart', name: '대형마트 (예시 위치)', distanceM: 1100, center: null }, // 위치 미확인 케이스
    ],
    sources: [PENDING_SOURCES.station],
  },
]

const benefits: BenefitListResponse['items'] = [
  {
    id: 'mock-b1',
    title: '청년 주거비 지원 (예시)',
    agency: '부산광역시',
    level: 'city',
    target: '부산 거주 무주택 청년',
    summary: '월세 일부를 일정 기간 지원하는 형태의 예시 항목이에요.',
    applyMethod: '온라인 · 행정복지센터',
    url: null,
    baseDate: null,
  },
  {
    id: 'mock-b2',
    title: '전입 가구 정착 지원 (예시)',
    agency: '해운대구',
    level: 'district',
    target: '최근 전입한 가구',
    summary: '전입 초기 생활 안정을 돕는 형태의 예시 항목이에요.',
    applyMethod: '구청 방문',
    url: null,
    baseDate: null,
  },
  {
    id: 'mock-b3',
    title: '청년 교통비 지원 (예시)',
    agency: '부산광역시',
    level: 'city',
    target: '19~34세 청년',
    summary: '대중교통 이용 요금 일부를 돌려주는 형태의 예시 항목이에요.',
    applyMethod: '온라인',
    url: null,
    baseDate: null,
  },
]

export const neighborhoodPreview: RecommendResponse = { isMock: true, neighborhoods }
export const benefitPreview: BenefitListResponse = { isMock: true, items: benefits, isCityWideFallback: false }
