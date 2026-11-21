// 생활 조건(FR-006) 입력 모델·검증. 추천 점수 계산과 혜택 자격 판단은 하지 않는다(백엔드 책임).
// 구·군/가구/연령/시설 코드값은 API 계약에서 미확정이므로 아래 값은 프론트의 임시 코드다.
import type { Code, LivingConditions } from '@/api/types'

export const HOUSEHOLD_OPTIONS = [
  { code: 'single', label: '1인 가구' },
  { code: 'couple', label: '부부·커플' },
  { code: 'with-children', label: '자녀 동반' },
  { code: 'other', label: '기타' },
] as const

export const HOUSING_OPTIONS = [
  { code: 'monthly', label: '월세', description: '보증금 + 월세' },
  { code: 'jeonse', label: '전세', description: '전세금' },
] as const

export const FACILITY_OPTIONS = [
  { code: 'subway-area', label: '도시철도역' },
  { code: 'mart', label: '대형마트' },
  { code: 'convenience-store', label: '편의점' },
  { code: 'park', label: '공원' },
  { code: 'hospital', label: '병원' },
  { code: 'library', label: '도서관' },
  { code: 'gym', label: '운동시설' },
  { code: 'cafe', label: '카페' },
] as const

export const AGE_OPTIONS = [
  { code: 'under-19', label: '19세 미만' },
  { code: '19-34', label: '19~34세' },
  { code: '35-49', label: '35~49세' },
  { code: '50-64', label: '50~64세' },
  { code: '65-plus', label: '65세 이상' },
] as const

/** 부산 16개 구·군 */
export const DISTRICTS = [
  '강서구', '금정구', '기장군', '남구', '동구', '동래구', '부산진구', '북구',
  '사상구', '사하구', '서구', '수영구', '연제구', '영도구', '중구', '해운대구',
] as const

export type HousingCode = (typeof HOUSING_OPTIONS)[number]['code']

/** 화면 입력 상태. 금액은 입력 중인 문자열(만원 단위)로 보관한다. */
export type ConditionsDraft = {
  workLocation: string
  householdType: Code
  housingType: HousingCode | ''
  deposit: string
  monthlyRent: string
  jeonse: string
  facilities: Code[]
  ageGroup: Code
  district: Code
}

export const EMPTY_DRAFT: ConditionsDraft = {
  workLocation: '',
  householdType: '',
  housingType: '',
  deposit: '',
  monthlyRent: '',
  jeonse: '',
  facilities: [],
  ageGroup: '',
  district: '',
}

export type FieldName = 'workLocation' | 'householdType' | 'housingType' | 'deposit' | 'monthlyRent' | 'jeonse' | 'facilities'
export type ConditionErrors = Partial<Record<FieldName, string>>

// 비정상 입력을 막기 위한 상한·하한(만원). 정책 기준이 아니다.
export const LIMITS = {
  deposit: { min: 0, max: 50_000 },
  monthlyRent: { min: 1, max: 500 },
  jeonse: { min: 100, max: 100_000 },
} as const
export const MAX_LOCATION = 30

export const PRESETS = {
  deposit: [500, 1000, 2000, 3000],
  monthlyRent: [30, 40, 50, 60, 80],
  jeonse: [5000, 10000, 15000, 20000, 30000],
} as const

/** 만원 단위 금액 표시. 예: 15000 → '1억 5,000만원' */
export function formatWon(manwon: number): string {
  if (manwon < 10_000) return `${manwon.toLocaleString('ko-KR')}만원`
  const eok = Math.floor(manwon / 10_000)
  const rest = manwon % 10_000
  return rest === 0 ? `${eok}억 원` : `${eok}억 ${rest.toLocaleString('ko-KR')}만원`
}

export const normalizeLocation = (text: string) => text.normalize('NFC').replace(/\s+/g, ' ').trim()

type AmountResult = { value: number; error?: never } | { value?: never; error: string }

export function parseAmount(raw: string, name: keyof typeof LIMITS): AmountResult {
  const text = raw.trim()
  if (text === '') return { error: '금액을 입력해 주세요.' }
  if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text)) {
    return { error: '정수 금액을 입력해 주세요. 쉼표는 예: 1,000처럼 넣을 수 있어요.' }
  }
  const { min, max } = LIMITS[name]
  const value = Number(text.replaceAll(',', ''))
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    return { error: `${formatWon(min)}~${formatWon(max)} 사이로 입력해 주세요.` }
  }
  return { value }
}

export type ConditionsResult = { ok: true; conditions: LivingConditions } | { ok: false; errors: ConditionErrors }

export function evaluateConditions(draft: ConditionsDraft): ConditionsResult {
  const errors: ConditionErrors = {}
  let budget: LivingConditions['budget'] | undefined

  const location = normalizeLocation(draft.workLocation)
  if (location === '') errors.workLocation = '직장·학교 위치를 입력해 주세요. 예: 서면역, 연산동'
  else if (location.length > MAX_LOCATION) errors.workLocation = `${MAX_LOCATION}자 이내로 입력해 주세요.`
  else if (!/^[가-힣A-Za-z0-9\s·\-().]+$/.test(location)) errors.workLocation = '한글, 영문, 숫자로 역이나 동 이름을 입력해 주세요.'
  else if (!/[가-힣A-Za-z]/.test(location)) errors.workLocation = '역이나 동 이름을 입력해 주세요. 예: 서면역, 연산동'

  if (!HOUSEHOLD_OPTIONS.some((o) => o.code === draft.householdType)) errors.householdType = '가구 형태를 선택해 주세요.'
  if (draft.housingType === 'monthly') {
    const deposit = parseAmount(draft.deposit, 'deposit')
    const rent = parseAmount(draft.monthlyRent, 'monthlyRent')
    if (deposit.error) errors.deposit = deposit.error
    if (rent.error) errors.monthlyRent = rent.error
    if (deposit.value !== undefined && rent.value !== undefined) {
      budget = { depositMax: deposit.value, monthlyRentMax: rent.value }
    }
  } else if (draft.housingType === 'jeonse') {
    const jeonse = parseAmount(draft.jeonse, 'jeonse')
    if (jeonse.error) errors.jeonse = jeonse.error
    // 현 계약 초안에서는 전세금 상한을 depositMax에 담는다.
    if (jeonse.value !== undefined) budget = { depositMax: jeonse.value, monthlyRentMax: null }
  } else {
    errors.housingType = '주거 형태를 선택해 주세요.'
  }

  const facilities = FACILITY_OPTIONS.map((o) => o.code).filter((code) => draft.facilities.includes(code))
  if (facilities.length === 0) errors.facilities = '선호하는 생활시설을 1개 이상 선택해 주세요.'
  if (!budget || Object.keys(errors).length > 0) return { ok: false, errors }
  return {
    ok: true,
    conditions: {
      workLocation: location,
      householdType: draft.householdType,
      housingType: draft.housingType,
      budget,
      facilities,
      ...(draft.ageGroup ? { ageGroup: draft.ageGroup } : {}),
      ...(draft.district ? { district: draft.district } : {}),
    },
  }
}

export const isEmptyDraft = (draft: ConditionsDraft) => JSON.stringify(draft) === JSON.stringify(EMPTY_DRAFT)

const label = (list: readonly { code: string; label: string }[], code: string) => list.find((o) => o.code === code)?.label ?? code

/** 저장 요약용 라벨. 선택하지 않은 항목은 포함하지 않는다. */
export function summarize(c: LivingConditions): string[] {
  const budget =
    c.housingType === 'monthly'
      ? `보증금 ${formatWon(c.budget.depositMax ?? 0)} · 월세 ${formatWon(c.budget.monthlyRentMax ?? 0)} 이하`
      : `전세금 ${formatWon(c.budget.depositMax ?? 0)} 이하`
  return [
    `${c.workLocation} 출퇴근·통학`,
    label(HOUSEHOLD_OPTIONS, c.householdType),
    label(HOUSING_OPTIONS, c.housingType),
    budget,
    ...c.facilities.map((f) => label(FACILITY_OPTIONS, f)),
    ...(c.ageGroup ? [label(AGE_OPTIONS, c.ageGroup)] : []),
    ...(c.district ? [`${c.district} 전입 예정`] : []),
  ]
}
