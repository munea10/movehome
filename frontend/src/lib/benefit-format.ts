import type { BenefitItem } from '@/api/types'
import { AGE_OPTIONS, HOUSEHOLD_OPTIONS } from './conditions'
import type { BenefitFilter } from './benefits-store'

/** 목록·상세 공통 필수 안내 문구(FR-011). */
export const FINAL_CHECK_NOTICE = '지원 대상 및 신청 가능 여부는 해당 기관에서 최종 확인해 주세요.'

export const LEVEL_LABEL: Record<BenefitItem['level'], string> = { city: '부산시 전체', district: '구·군' }

const labelOf = (list: readonly { code: string; label: string }[], code: string) => list.find((o) => o.code === code)?.label ?? code

/** 조회에 쓴 조건의 표시용 라벨. */
export const filterLabels = (f: BenefitFilter) => [
  f.district,
  labelOf(AGE_OPTIONS, f.ageGroup),
  labelOf(HOUSEHOLD_OPTIONS, f.householdType),
]

export const sameFilter = (a: BenefitFilter, b: BenefitFilter) =>
  a.district === b.district && a.ageGroup === b.ageGroup && a.householdType === b.householdType

/** ISO 날짜 → '2026.11.20 기준'. 없으면 null(미확인). */
export function formatBaseDate(baseDate: string | null | undefined): string | null {
  return baseDate ? `${baseDate.slice(0, 10).replaceAll('-', '.')} 기준` : null
}
