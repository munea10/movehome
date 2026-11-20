import { apiPost, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import type { LivingConditions, RecommendResponse } from './types'

// 추천 점수 계산은 백엔드 책임이다. 조건은 POST 본문으로 보낸다.
export const recommendNeighborhoods = (conditions: LivingConditions, opts?: RequestOptions) =>
  apiPost<RecommendResponse>('/api/neighborhoods/recommend', conditions, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.text,
  })

/** 조건 확정 또는 수동 재시도 시 mutate를 호출한다. */
export function useNeighborhoodRecommendation() {
  return useMutation({ mutationFn: (conditions: LivingConditions) => recommendNeighborhoods(conditions), retry: false })
}
import { useMutation } from '@tanstack/react-query'
