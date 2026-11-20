import { useMutation } from '@tanstack/react-query'
import { apiPost, type RequestOptions } from './client'
import type { BenefitListResponse, Code } from './types'

export type BenefitQuery = { district?: Code; ageGroup?: Code; householdType?: Code }

export const getBenefits = ({ district, ageGroup, householdType }: BenefitQuery, opts?: RequestOptions) =>
  apiPost<BenefitListResponse>('/api/benefits', { district, ageGroup, householdType }, opts)

/** 조건 확정 또는 수동 재시도 시 mutate를 호출한다. */
export function useBenefitSearch() {
  return useMutation({ mutationFn: (conditions: BenefitQuery) => getBenefits(conditions), retry: false })
}
