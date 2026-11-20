import { createBrowserRouter } from 'react-router-dom'
import { AppLayout } from '@/components/layout/app-layout'
import { ChatPage } from '@/pages/chat-page'
import { ConditionsPage } from '@/pages/conditions-page'
import { HomePage } from '@/pages/home-page'
import { NotFoundPage } from '@/pages/not-found-page'
import { PlaceholderPage } from '@/pages/placeholder-page'
import { ROUTES } from './routes'

export const router = createBrowserRouter([
  {
    element: <AppLayout />,
    children: [
      { index: true, element: <HomePage /> },
      // UI-01 ~ UI-09: 다음 단계에서 각 페이지 컴포넌트로 교체
      { path: ROUTES.chat.path, element: <ChatPage /> }, // UI-01 구현됨
      { path: ROUTES.conditions.path, element: <ConditionsPage /> }, // UI-02 구현됨(입력·검증·임시 저장)
      ...Object.values(ROUTES)
        .filter((route) => route.path !== ROUTES.chat.path && route.path !== ROUTES.conditions.path)
        .map((route) => ({
          path: route.path,
          element: <PlaceholderPage route={route} />,
        })),
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])
