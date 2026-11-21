import type { DataSourceListResponse } from '@/api/types'

// ⚠️ 개발용 예시 응답. 데이터명·기관·이용 조건·갱신 주기는 요구사항명세서의 데이터 요구사항(7장) 기준으로 옮겼다.
// 실제 수집은 시작 전이므로 정보 기준일과 원문 링크는 확인되지 않은 값으로 null을 둔다(임의로 만들지 않는다).
const pending = { baseDate: null, url: null }

export const dataSourcePreview: DataSourceListResponse = {
  isMock: true,
  items: [
    { id: 'benefits', name: '공공서비스(혜택) 정보', agency: '행정안전부 · 대한민국 공공서비스(혜택) 정보 (공공데이터포털 Open API)', usageTerms: '이용허락범위 제한 없음. 소관 기관이 부산광역시·부산 구·군인 서비스 중심으로 사용', updateCycle: '주 1회 수집', ...pending },
    { id: 'rent', name: '아파트 전월세 실거래가', agency: '국토교통부 · 아파트 전월세 실거래가 자료 (공공데이터포털 Open API)', usageTerms: '이용허락범위 제한 없음. 부산 16개 구·군, 최근 12개월 자료 사용', updateCycle: '월 1회 수집', ...pending },
    { id: 'subway', name: '도시철도 역정보', agency: '부산교통공사 · 도시철도 역정보 (공공데이터포털)', usageTerms: '이용허락범위 제한 없음', updateCycle: '노선 변경 시 수집', ...pending },
    { id: 'waste', name: '생활쓰레기 배출정보', agency: '행정안전부 · 생활쓰레기배출정보 (전국 표준데이터)', usageTerms: '이용허락범위 제한 없음. 부산 구·군 자료만 사용', updateCycle: '갱신 시 수집', ...pending },
    { id: 'schools', name: '학교 기본정보', agency: 'NEIS 교육정보 개방 포털 학교기본정보 Open API (부산광역시교육청)', usageTerms: '포털 이용약관에 따른 출처 표시', updateCycle: '학기별 1회 수집', ...pending },
    { id: 'map', name: '지도·생활시설 위치', agency: '카카오맵 JavaScript API, 카카오 로컬 API (주소 변환, 카테고리 장소 검색)', usageTerms: '카카오 개발자 이용약관·일일 쿼터 준수. 결과는 카카오맵 위에만 표시하며 이용약관 확인 전 저장·캐시하지 않음', updateCycle: null, ...pending },
    { id: 'guides', name: '정착 안내 문서', agency: '부산광역시·구청 홈페이지 공개 안내문 (전입신고, 확정일자, 생활 안내 등)', usageTerms: '공공누리 유형을 확인해 출처표시 조건으로 이용 가능한 문서만 사용. 문서별 출처 URL·수집일 기록', updateCycle: null, ...pending },
  ],
}
