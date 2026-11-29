import type { AdminDatasetId } from '@/api/types'

// 관리자가 선택할 수 있는 데이터 종류(SRS 8장 DATA-01~07, UC-008). 코드값(id)은 서버와 합의 전 제안이다.
// 실제 수집·정제·임베딩·적재는 백엔드 DataCollector(COMP-11)가 하며, 이 목록은 화면 선택용이다.
export type AdminDataset = {
  id: AdminDatasetId
  dataId: string
  name: string
  provider: string
  /** 정형 데이터는 RDB 적재, 문서형은 조각 분할·임베딩 후 Vector DB 적재(UC-008 4단계) */
  kind: 'structured' | 'document' | 'index'
  cycle: string
}

export const ADMIN_DATASETS: readonly AdminDataset[] = [
  { id: 'benefits', dataId: 'DATA-01', name: '공공서비스(혜택) 정보', provider: '행정안전부 · 공공데이터포털', kind: 'structured', cycle: '주 1회' },
  { id: 'rent', dataId: 'DATA-02', name: '아파트 전월세 실거래가', provider: '국토교통부 · 공공데이터포털', kind: 'structured', cycle: '월 1회' },
  { id: 'stations', dataId: 'DATA-03', name: '도시철도 역정보', provider: '부산교통공사 · 공공데이터포털', kind: 'structured', cycle: '노선 변경 시' },
  { id: 'waste', dataId: 'DATA-04', name: '생활쓰레기 배출정보', provider: '행정안전부 · 전국 표준데이터', kind: 'structured', cycle: '구·군 자료 갱신 시' },
  { id: 'schools', dataId: 'DATA-05', name: '학교 기본정보', provider: '교육부 NEIS · 부산광역시교육청', kind: 'structured', cycle: '학기별 1회' },
  { id: 'documents', dataId: 'DATA-07', name: '정착 안내 문서', provider: '부산광역시·구청 공개 안내문', kind: 'document', cycle: '이용 조건 확인 후 정기 수집' },
  { id: 'rent_csv', dataId: 'DATA-02-CSV', name: '전월세 실거래가 CSV(내부 검증용)', provider: '국토교통부 실거래가 공개시스템', kind: 'structured', cycle: '수동 내려받기' },
  { id: 'admin_dongs', dataId: 'ADM-01', name: '행정동 코드·경계', provider: '행정안전부 · 국가데이터처(SGIS)', kind: 'structured', cycle: '변경 시' },
  { id: 'benefits_index', dataId: 'DATA-01', name: '혜택 근거 색인(벡터, 새 후보 컬렉션)', provider: '로컬 임베딩 · ChromaDB', kind: 'index', cycle: '혜택 갱신 후 수동' },
  { id: 'documents_index', dataId: 'DATA-07', name: '정착 문서 색인(벡터)', provider: '로컬 임베딩 · ChromaDB', kind: 'index', cycle: '승인 문서 갱신 후 수동' },
]

export const datasetName = (id: AdminDatasetId) => ADMIN_DATASETS.find((dataset) => dataset.id === id)?.name ?? id

/** 지도·생활시설 위치(DATA-06)는 카카오 저장·캐시 허용 범위를 확인하기 전에는 수집 대상이 아니다. */
export const EXCLUDED_DATASET_NOTE = '지도·생활시설 위치(DATA-06)는 카카오 이용약관의 저장·캐시 허용 범위를 확인하기 전에는 수집 대상에서 제외해요.'
