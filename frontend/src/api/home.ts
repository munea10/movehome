import { useQuery } from '@tanstack/react-query'
import { homePreviewMock } from '@/mocks/home'
import { apiGet, mockDelay, USE_MOCK } from './client'
import type { HomePreviewResponse } from './types'

// 화면은 이 서비스 함수만 사용한다. Mock ↔ 실제 API 교체는 이 파일에서만 일어난다.
// (다음 단계에서 MSW 핸들러로 옮기면 USE_MOCK 분기 없이 apiGet만 남는다.)
export async function getHomePreview(signal?: AbortSignal): Promise<HomePreviewResponse> {
  if (USE_MOCK) {
    await mockDelay()
    return homePreviewMock
  }
  return apiGet<HomePreviewResponse>('/api/home/preview', signal)
}

export function useHomePreview() {
  return useQuery({ queryKey: ['home-preview'], queryFn: ({ signal }) => getHomePreview(signal) })
}
