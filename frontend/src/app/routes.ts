// 화면 ID(SRS 6.1)와 경로를 한곳에서 관리한다.
export type RouteInfo = {
  path: string
  uiId: string
  title: string
  description: string
  requirements: string[]
  inNav?: boolean
  navLabel?: string
}

export const ROUTES = {
  chat: {
    path: '/chat',
    uiId: 'UI-01',
    title: 'AI 정착 상담',
    navLabel: 'AI 정착 상담',
    inNav: true,
    description: '전입 절차·생활 규칙을 공공 문서 근거와 함께 답변합니다.',
    requirements: ['FR-001', 'FR-002', 'FR-003', 'FR-004', 'FR-005', 'FR-019'],
  },
  conditions: {
    path: '/conditions',
    uiId: 'UI-02',
    title: '생활 조건 입력',
    description: '동네 추천과 혜택 조회에 함께 쓰는 조건을 입력합니다.',
    requirements: ['FR-006'],
  },
  neighborhoods: {
    path: '/neighborhoods',
    uiId: 'UI-03',
    title: '동네 추천',
    navLabel: '동네 추천',
    inNav: true,
    description: '생활 조건에 맞는 동네 3곳을 추천하고 지도에 표시합니다.',
    requirements: ['FR-007', 'FR-008'],
  },
  compare: {
    path: '/neighborhoods/compare',
    uiId: 'UI-04',
    title: '동네 비교',
    description: '선택한 동네 2~3곳의 주거비·역 거리·선호 시설 수를 비교합니다.',
    requirements: ['FR-009'],
  },
  benefits: {
    path: '/benefits',
    uiId: 'UI-05',
    title: '지원 혜택',
    navLabel: '지원 혜택',
    inNav: true,
    description: '구·군, 연령대, 가구 형태에 맞는 부산 지원 혜택을 안내합니다.',
    requirements: ['FR-010', 'FR-011'],
  },
  image: {
    path: '/image',
    uiId: 'UI-06',
    title: '사진으로 질문하기',
    description: '안내문 요약과 버릴 물품의 배출 방법을 안내합니다.',
    requirements: ['FR-012', 'FR-013', 'FR-014'],
  },
  schools: {
    path: '/schools',
    uiId: 'UI-07',
    title: '학교 정보',
    navLabel: '학교 정보',
    inNav: true,
    description: '동네 주변 반경 2km 초·중·고등학교 정보를 보여줍니다.',
    requirements: ['FR-015', 'FR-016'],
  },
  dataSources: {
    path: '/data-sources',
    uiId: 'UI-08',
    title: '데이터 출처',
    navLabel: '데이터 출처',
    inNav: true,
    description: '서비스가 사용하는 데이터의 출처·이용 조건·기준일을 안내합니다.',
    requirements: ['FR-017', 'NFR-010'],
  },
  admin: {
    path: '/admin',
    uiId: 'UI-09',
    title: '관리자 데이터 관리',
    description: '데이터 종류별 수집·색인 작업을 실행하고 결과를 확인합니다. (일반 메뉴 미노출)',
    requirements: ['FR-018', 'NFR-007'],
  },
} satisfies Record<string, RouteInfo>

/** 혜택 상세 경로. 혜택 ID만 담으며 개인 조건은 넣지 않는다. */
export const benefitDetailPath = (id: string) => `${ROUTES.benefits.path}/${encodeURIComponent(id)}`

export const NAV_ITEMS = Object.values(ROUTES).filter((r): r is RouteInfo & { inNav: true } =>
  Boolean((r as RouteInfo).inNav),
)
