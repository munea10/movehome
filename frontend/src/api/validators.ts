import { safeHttpUrl } from './benefits'

// 응답 검증 공통 조각(동네·학교). 비즈니스 값의 정확성은 백엔드 책임이며 여기서는 형식만 확인한다.
export const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
export const isText = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
export const isNum = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
export const isNullableNum = (value: unknown) => value === null || isNum(value)

export const isLatLng = (value: unknown) =>
  isRecord(value) && isNum(value.lat) && isNum(value.lng) && Math.abs(value.lat) <= 90 && Math.abs(value.lng) <= 180
/** 위치를 모르면 null 또는 생략을 허용한다. */
export const isOptionalLatLng = (value: unknown) => value === undefined || value === null || isLatLng(value)

/** 출처. 실제 응답은 유효한 원문 링크가 필수이고, Mock은 링크 없음(연동 예정)을 허용한다. */
export function isSource(value: unknown, allowMissingLink: boolean): boolean {
  if (!isRecord(value)) return false
  const { title, provider, url, baseDate } = value
  return isText(title) && isText(provider) && (baseDate === null || typeof baseDate === 'string') &&
    (url === null ? allowMissingLink : safeHttpUrl(url) !== null)
}
