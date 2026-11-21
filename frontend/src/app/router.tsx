import { createBrowserRouter } from 'react-router-dom'
import { AppLayout } from '@/components/layout/app-layout'
import { BenefitDetailPage } from '@/pages/benefit-detail-page'
import { BenefitsPage } from '@/pages/benefits-page'
import { ChatPage } from '@/pages/chat-page'
import { ConditionsPage } from '@/pages/conditions-page'
import { DataSourcesPage } from '@/pages/data-sources-page'
import { HomePage } from '@/pages/home-page'
import { ImagePage } from '@/pages/image-page'
import { NeighborhoodsPage } from '@/pages/neighborhoods-page'
import { NotFoundPage } from '@/pages/not-found-page'
import { PlaceholderPage } from '@/pages/placeholder-page'
import { ROUTES } from './routes'

const IMPLEMENTED_PATHS: string[] = [ROUTES.chat.path, ROUTES.conditions.path, ROUTES.benefits.path, ROUTES.dataSources.path, ROUTES.neighborhoods.path, ROUTES.image.path]

export const router = createBrowserRouter([
  {
    element: <AppLayout />,
    children: [
      { index: true, element: <HomePage /> },
      // UI-01 ~ UI-09: 다음 단계에서 각 페이지 컴포넌트로 교체
      { path: ROUTES.chat.path, element: <ChatPage /> }, // UI-01 구현됨
      { path: ROUTES.conditions.path, element: <ConditionsPage /> }, // UI-02 구현됨(입력·검증·임시 저장)
      { path: ROUTES.benefits.path, element: <BenefitsPage /> }, // UI-05 구현됨(Mock 연동)
      { path: ROUTES.image.path, element: <ImagePage /> }, // UI-06 구현됨(Mock 연동)
      { path: ROUTES.neighborhoods.path, element: <NeighborhoodsPage /> }, // UI-03 구현됨(Mock 연동)
      { path: ROUTES.dataSources.path, element: <DataSourcesPage /> }, // UI-08 구현됨(Mock 연동)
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
