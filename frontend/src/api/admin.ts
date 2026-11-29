import { apiGet, apiPost, apiPostEmpty, type RequestOptions } from './client'
import { isMockEnabledFor } from './mock-config'
import { isRecord, isText } from './validators'
import type { AdminDatasetId, AdminDatasetsResponse, AdminFeedbackSummary, AdminJob, AdminLoginResponse } from './types'

/** 상태 변경 요청의 CSRF 머리글(서버 app/admin_auth.py) */
export const ADMIN_CSRF_HEADER = 'X-MoveHome-Admin-CSRF'

// 관리자 인증·데이터 갱신(FR-018, NFR-007). 인증과 권한 검증은 서버가 한다.
// 프론트는 비밀번호·토큰을 저장하지 않고, 서버가 인증을 확인해 준 응답일 때만 로그인된 화면을 보여 준다.

export const ADMIN_FIELD_MAX = 100
export const ADMIN_DATASET_IDS: readonly AdminDatasetId[] = ['benefits', 'rent', 'stations', 'waste', 'schools', 'documents', 'rent_csv', 'admin_dongs', 'benefits_index', 'documents_index']
const JOB_STATUSES = ['queued', 'running', 'succeeded', 'failed']

export const isAdminDataset = (value: unknown): value is AdminDatasetId =>
  typeof value === 'string' && (ADMIN_DATASET_IDS as readonly string[]).includes(value)
export const isAdminJobId = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,100}$/.test(value)

/** Mock 모드는 isMock: true만, 실제 모드는 Mock 표시가 없는 응답만 받는다. */
const modeMatches = (body: Record<string, unknown>) =>
  isMockEnabledFor('admin') ? body.isMock === true : body.isMock === undefined || body.isMock === false

const isIsoDate = (value: unknown) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value) && !Number.isNaN(Date.parse(value))

/** 실제 서버는 CSRF 토큰을 함께 준다(없으면 상태 변경 요청을 할 수 없으므로 로그인으로 보지 않는다). */
export function isValidLogin(body: unknown): boolean {
  return isRecord(body) && body.authenticated === true && modeMatches(body) &&
    (isMockEnabledFor('admin') || (typeof body.csrfToken === 'string' && /^[A-Za-z0-9_-]{20,200}$/.test(body.csrfToken)))
}

const isCount = (value: unknown) => Number.isInteger(value) && (value as number) >= 0
const isNullableIso = (value: unknown) => value === null || isIsoDate(value)

function isDatasetState(value: unknown): boolean {
  if (!isRecord(value) || !isAdminDataset(value.dataset) || !isText(value.name) || typeof value.runnable !== 'boolean') return false
  const { schedule } = value
  if (!isRecord(schedule) || typeof schedule.automatic !== 'boolean' || typeof schedule.enabled !== 'boolean' || !isText(schedule.policy)) return false
  if (!isNullableIso(schedule.nextRunAt)) return false
  if (!(value.runnable ? value.unavailableReason === null : isText(value.unavailableReason))) return false
  return ['queued', 'running', 'succeeded', 'failed', 'never'].includes(value.status as string) &&
    (value.lastJob === null || isValidJob(value.lastJob, { dataset: value.dataset })) &&
    [value.lastSuccessAt, value.sourceBaseDate, value.sourceCollectedAt].every(isNullableIso) &&
    (value.lastProcessedCount === null || isCount(value.lastProcessedCount))
}

export function isValidDatasets(body: unknown): boolean {
  return isRecord(body) && modeMatches(body) && typeof body.schedulerEnabled === 'boolean' && Array.isArray(body.items) &&
    body.items.every(isDatasetState) && new Set(body.items.map((item: { dataset: string }) => item.dataset)).size === body.items.length
}

function isValidFeedbackSummary(body: unknown): boolean {
  return isRecord(body) && modeMatches(body) && isCount(body.helpful) && isCount(body.notHelpful) && Array.isArray(body.byKind) &&
    body.byKind.every((k) => isRecord(k) && isText(k.kind) && isCount(k.helpful) && isCount(k.notHelpful))
}

const csrf = (token: string | null) => (token ? { [ADMIN_CSRF_HEADER]: token } : undefined)

/** expected가 있으면 요청한 작업·데이터 종류와 같은 응답만 받는다. */
function isValidJob(body: unknown, expected?: { dataset?: AdminDatasetId; jobId?: string }): boolean {
  if (!isRecord(body) || !modeMatches(body)) return false
  const { jobId, dataset, status, processedCount, finishedAt, baseDate, failureCode, keptExistingData } = body
  if (!isAdminJobId(jobId) || !isAdminDataset(dataset) || !JOB_STATUSES.includes(status as string)) return false
  if (expected?.dataset && dataset !== expected.dataset) return false
  if (expected?.jobId && jobId !== expected.jobId) return false
  if (!(processedCount === null || (Number.isInteger(processedCount) && (processedCount as number) >= 0))) return false
  if (!(finishedAt === null || isIsoDate(finishedAt)) || !(baseDate === null || isIsoDate(baseDate))) return false
  if (!(failureCode === null || (typeof failureCode === 'string' && /^[A-Z0-9_]{1,40}$/.test(failureCode)))) return false
  if (!(keptExistingData === null || typeof keptExistingData === 'boolean')) return false
  switch (status) {
    case 'queued':
    case 'running':
      return finishedAt === null && failureCode === null && keptExistingData === null
    case 'succeeded':
      return finishedAt !== null && processedCount !== null && failureCode === null && keptExistingData === null
    default: // failed
      return finishedAt !== null && isText(failureCode) && typeof keptExistingData === 'boolean'
  }
}

/** 로그인 정보는 POST 본문으로만 보낸다. URL·저장소·로그에 남기지 않는다. */
export const adminLogin = (username: string, password: string, opts?: RequestOptions) =>
  apiPost<AdminLoginResponse>('/api/admin/login', { username, password }, { ...opts, validate: isValidLogin })

export const startAdminJob = (dataset: AdminDatasetId, token: string | null, opts?: RequestOptions) =>
  apiPost<AdminJob>('/api/admin/jobs', { dataset }, { ...opts, headers: csrf(token), validate: (body) => isValidJob(body, { dataset }) })

/** 서버 세션을 폐기한다(쿠키도 지운다). */
export const adminLogout = (token: string | null, opts?: RequestOptions) =>
  apiPostEmpty('/api/admin/logout', { ...opts, headers: csrf(token) })

export const getAdminDatasets = (opts?: RequestOptions) =>
  apiGet<AdminDatasetsResponse>('/api/admin/datasets', { ...opts, validate: isValidDatasets })

export const getAdminFeedback = (opts?: RequestOptions) =>
  apiGet<AdminFeedbackSummary>('/api/admin/feedback', { ...opts, validate: isValidFeedbackSummary })

export const getAdminJob = (jobId: string, dataset: AdminDatasetId, opts?: RequestOptions) =>
  apiGet<AdminJob>(`/api/admin/jobs/${encodeURIComponent(jobId)}`, { ...opts, validate: (body) => isValidJob(body, { jobId, dataset }) })
