import { apiGet, REQUEST_TIMEOUT_MS, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'

/** 위치 자동완성 후보(FR-006). 좌표가 확인된 역·행정동 이름만 서버가 준다. */
export type LocationSuggestion = { label: string; kind: 'station' | 'dong'; detail: string | null }

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)

function isValid(body: unknown): body is { items: LocationSuggestion[] } {
  return isRecord(body) && Array.isArray(body.items) && body.items.length <= 8 && body.items.every((item) =>
    isRecord(item) && typeof item.label === 'string' && item.label.length > 0 && item.label.length <= 60 &&
    (item.kind === 'station' || item.kind === 'dong') && (item.detail === null || typeof item.detail === 'string'))
}

/** 역·동 이름처럼 보일 때만 묻는다(숫자가 든 주소는 URL에 넣지 않는다). Mock 모드에서는 부르지 않는다. */
export function canSuggest(text: string): boolean {
  const value = text.trim()
  return value.length >= 1 && value.length <= 30 && !/\d/.test(value) && !isMockEnabledFor('conditions')
}

export const suggestLocations = async (text: string, opts?: RequestOptions): Promise<LocationSuggestion[]> => {
  const body = await apiGet<{ items: LocationSuggestion[] }>(`/api/locations/suggest?q=${encodeURIComponent(text.trim())}`, {
    ...opts,
    timeoutMs: opts?.timeoutMs ?? REQUEST_TIMEOUT_MS.default,
    validate: isValid,
  })
  return body.items
}
