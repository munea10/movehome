import { isMockEnabledFor } from '@/api/mock-config'

/**
 * MSW 시작. 기능 단위 전환:
 * - VITE_USE_MOCK=false            → MSW를 켜지 않음(전부 실제 API)
 * - VITE_MOCK_DISABLE=benefits,... → 해당 기능만 실제 API 사용(나머지는 Mock 유지)
 * 핸들러가 없는 요청은 그대로 네트워크로 나간다(onUnhandledFrame: 'bypass').
 */
export async function enableMocking() {
  const [{ setupWorker }, { handlerGroups }] = await Promise.all([
    import('msw/browser'),
    import('./handlers'),
  ])
  const handlers = Object.entries(handlerGroups)
    .filter(([name]) => isMockEnabledFor(name))
    .flatMap(([, h]) => h)
  await setupWorker(...handlers).start({
    onUnhandledFrame: 'bypass',
    quiet: true,
    serviceWorker: { url: `${import.meta.env.BASE_URL}mockServiceWorker.js` },
  })
}
