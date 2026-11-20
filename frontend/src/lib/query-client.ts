import { QueryClient } from '@tanstack/react-query'
import { ApiError } from '@/api/errors'

/**
 * 요청 재시도 정책(프론트).
 * - POST(mutation)는 자동 재시도하지 않는다. 중복 저장·중복 AI 호출 방지.
 * - GET 조회는 네트워크 실패에 한해 1회만 자동 재시도한다. 시간 초과·서버 오류는 사용자가 직접 재시도한다.
 * - 백엔드가 외부 API(LLM, 공공데이터)에 하는 1회 재시도(NFR-002)와는 별개다.
 */
export function shouldRetryQuery(failureCount: number, error: unknown) {
  return failureCount < 1 && error instanceof ApiError && error.code === 'NETWORK_ERROR'
}

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: shouldRetryQuery, staleTime: 60_000, refetchOnWindowFocus: false },
    mutations: { retry: false },
  },
})
