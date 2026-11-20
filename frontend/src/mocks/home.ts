import type { HomePreviewResponse } from '@/api/types'

// ⚠️ 개발용 예시 데이터. 실제 공공데이터·실거래가·혜택 정보가 아니다.
// 동 이름만 실제 지명이고, 수치·혜택명·추천 이유는 화면 확인용으로 임의 작성했다.
export const homePreviewMock: HomePreviewResponse = {
  isMock: true,
  conditionLabel: ['서면역 출근', '월세', '1인 가구', '도시철도역·대형마트 선호'],
  neighborhoods: [
    {
      id: 'mock-jeonpo',
      rank: 1,
      name: '전포동',
      district: '부산진구',
      reason: '예산 범위 안이고 출근역과 가까운 역세권이에요.',
      avgMonthlyRent: 48,
      avgDeposit: 1000,
      nearestStation: { name: '전포역', line: '2호선', distanceM: 420 },
      facilityCount: 6,
      mapPosition: { x: 34, y: 38 },
    },
    {
      id: 'mock-yeonsan',
      rank: 2,
      name: '연산동',
      district: '연제구',
      reason: '환승역 주변으로 생활시설이 모여 있어요.',
      avgMonthlyRent: 42,
      avgDeposit: 800,
      nearestStation: { name: '연산역', line: '1·3호선', distanceM: 610 },
      facilityCount: 8,
      mapPosition: { x: 62, y: 24 },
    },
    {
      id: 'mock-daeyeon',
      rank: 3,
      name: '대연동',
      district: '남구',
      reason: '공원이 가깝고 대학가 생활권이에요.',
      avgMonthlyRent: null,
      avgDeposit: null,
      nearestStation: { name: '대연역', line: '2호선', distanceM: 750 },
      facilityCount: 4,
      mapPosition: { x: 52, y: 66 },
    },
  ],
  benefits: [
    {
      id: 'mock-b1',
      title: '청년 주거비 지원 (예시)',
      agency: '부산광역시',
      level: 'city',
      target: '부산 거주 무주택 청년',
      summary: '월세 일부를 일정 기간 지원하는 형태의 예시 항목이에요.',
      applyMethod: '온라인 · 행정복지센터',
    },
    {
      id: 'mock-b2',
      title: '전입 가구 정착 지원 (예시)',
      agency: '해운대구',
      level: 'district',
      target: '최근 전입한 가구',
      summary: '전입 초기 생활 안정을 돕는 형태의 예시 항목이에요.',
      applyMethod: '구청 방문',
    },
    {
      id: 'mock-b3',
      title: '청년 교통비 지원 (예시)',
      agency: '부산광역시',
      level: 'city',
      target: '19~34세 청년',
      summary: '대중교통 이용 요금 일부를 돌려주는 형태의 예시 항목이에요.',
      applyMethod: '온라인',
    },
  ],
  sources: [
    { title: '아파트 전월세 실거래가 (연동 예정)', provider: '국토교통부', url: null, baseDate: null },
    { title: '대한민국 공공서비스(혜택) 정보 (연동 예정)', provider: '행정안전부', url: null, baseDate: null },
  ],
}
