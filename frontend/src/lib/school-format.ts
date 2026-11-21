import type { SchoolLevel, SchoolRadius } from '@/api/types'

export const SCHOOL_LEVEL_LABEL: Record<SchoolLevel, string> = { elementary: '초등학교', middle: '중학교', high: '고등학교' }
export const SCHOOL_LEVELS: readonly SchoolLevel[] = ['elementary', 'middle', 'high']

/** 340 → '340m', 1240 → '1.2km'. 모르면 null. */
export function formatDistance(distanceM: number | null): string | null {
  if (distanceM === null) return null
  return distanceM < 1000 ? `${Math.round(distanceM)}m` : `${(distanceM / 1000).toFixed(1)}km`
}

export const radiusLabel = (radiusM: SchoolRadius) => `${radiusM / 1000}km`
