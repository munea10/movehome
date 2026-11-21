import { useQuery } from '@tanstack/react-query'
import { apiGet, type RequestOptions } from './client'
import { safeHttpUrl } from './benefits'
import { isMockEnabledFor } from './mock-config'
import type { DataSourceListResponse } from './types'

// 데이터 출처 목록(FR-017). 개인 정보가 없는 공개 정보라 조건 없이 GET으로 조회한다.
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0

function isDataSource(value: unknown, allowMissingLink: boolean): boolean {
  if (!isRecord(value)) return false
  const { id, name, agency, usageTerms, updateCycle, baseDate, url } = value
  return typeof id === 'string' && /^[A-Za-z0-9_-]{1,50}$/.test(id) && [name, agency, usageTerms].every(isText) &&
    (updateCycle === null || isText(updateCycle)) &&
    (baseDate === null || (typeof baseDate === 'string' && /^\d{4}-\d{2}-\d{2}/.test(baseDate) && !Number.isNaN(Date.parse(baseDate)))) &&
    (url === null ? allowMissingLink : safeHttpUrl(url) !== null)
}

/** Mock 모드는 isMock: true만, 실제 모드는 Mock 표시가 없는 응답만 받는다. 실제 응답은 유효한 원문 링크가 필수다. */
function isValidList(body: unknown): boolean {
  const mock = isMockEnabledFor('dataSources')
  return isRecord(body) && (mock ? body.isMock === true : body.isMock === undefined || body.isMock === false) &&
    Array.isArray(body.items) && body.items.every((item) => isDataSource(item, mock)) &&
    new Set(body.items.map((item: { id: string }) => item.id)).size === body.items.length
}

export const getDataSources = (opts?: RequestOptions) =>
  apiGet<DataSourceListResponse>('/api/data-sources', { ...opts, validate: isValidList })

export function useDataSources() {
  return useQuery({ queryKey: ['data-sources'], queryFn: ({ signal }) => getDataSources({ signal }) })
}
