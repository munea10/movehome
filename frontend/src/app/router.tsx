import { createBrowserRouter, Navigate } from 'react-router-dom'
import { AppLayout } from '@/components/layout/app-layout'
import { AdminPage } from '@/pages/admin-page'
import { BenefitDetailPage } from '@/pages/benefit-detail-page'
import { BenefitsPage } from '@/pages/benefits-page'
import { ChatPage } from '@/pages/chat-page'
import { ConditionsPage } from '@/pages/conditions-page'
import { DataSourcesPage } from '@/pages/data-sources-page'
import { HomePage } from '@/pages/home-page'
import { NeighborhoodComparePage } from '@/pages/neighborhood-compare-page'
import { NeighborhoodsPage } from '@/pages/neighborhoods-page'
import { NotFoundPage } from '@/pages/not-found-page'
import { PlaceholderPage } from '@/pages/placeholder-page'
import { SchoolsPage } from '@/pages/schools-page'
import { ROUTES } from './routes'

const IMPLEMENTED_PATHS: string[] = [ROUTES.chat.path, ROUTES.conditions.path, ROUTES.benefits.path, ROUTES.dataSources.path, ROUTES.neighborhoods.path, ROUTES.compare.path, ROUTES.schools.path, ROUTES.image.path, ROUTES.admin.path]

export const router = createBrowserRouter([
  {
    element: <AppLayout />,
    children: [
      { index: true, element: <HomePage /> },
      // UI-01 ~ UI-09: 다음 단계에서 각 페이지 컴포넌트로 교체
      { path: ROUTES.chat.path, element: <ChatPage /> }, // UI-01 구현됨
      { path: ROUTES.conditions.path, element: <ConditionsPage /> }, // UI-02 구현됨(입력·검증·임시 저장)
      { path: ROUTES.benefits.path, element: <BenefitsPage /> }, // UI-05 구현됨(Mock 연동)
      // UI-06: 사진 질문 결과는 상담 대화 영역(UI-01)에 표시한다. 기존 /image 링크는 상담 화면으로 이동한다.
      { path: ROUTES.image.path, element: <Navigate to={ROUTES.chat.path} replace /> },
      { path: ROUTES.neighborhoods.path, element: <NeighborhoodsPage /> }, // UI-03 구현됨(Mock 연동)
      { path: ROUTES.compare.path, element: <NeighborhoodComparePage /> }, // UI-04 구현됨(Mock 연동)
      { path: ROUTES.schools.path, element: <SchoolsPage /> }, // UI-07 구현됨(Mock 연동)
      { path: ROUTES.dataSources.path, element: <DataSourcesPage /> }, // UI-08 구현됨(Mock 연동)
      { path: ROUTES.admin.path, element: <AdminPage /> }, // UI-09 구현됨(Mock, 일반 메뉴 미노출)
      { path: `${ROUTES.benefits.path}/:benefitId`, element: <BenefitDetailPage /> },
      ...Object.values(ROUTES)
        .filter((route) => !IMPLEMENTED_PATHS.includes(route.path))
        .map((route) => ({
          path: route.path,
          element: <PlaceholderPage route={route} />,
        })),
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])
