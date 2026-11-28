import { apiDelete, apiGet, apiPostEmpty, apiPut, CLOSED_HEADER, type RequestOptions } from './client'
import { ApiError, fallbackMessage } from './errors'
import { isMockEnabledFor } from './mock-config'
import { isRecord } from './validators'
import type { LivingConditions, SessionConditionsResponse } from './types'

// 익명 서버 세션의 생활 조건(FR-006, UC-006, NFR-003).
// 세션은 서버가 HttpOnly 쿠키로 구분한다. 프론트는 토큰을 읽거나 저장하지 않는다(credentials: 'include').

const BASE = '/api/session'

function isValidConditionsResponse(body: unknown): boolean {
  if (!isRecord(body)) return false
  const mock = isMockEnabledFor('session')
  const modeOk = mock ? body.isMock === true : body.isMock === undefined || body.isMock === false
  return modeOk && (body.conditions === null || isRecord(body.conditions))
}

/** 저장된 조건. 세션이 없으면 null. 만료된 세션이면 SESSION_EXPIRED 오류. 조건 값 자체의 검증은 호출하는 저장소가 한다. */
export async function fetchSessionConditions(opts?: RequestOptions): Promise<unknown> {
  const body = await apiGet<SessionConditionsResponse>(`${BASE}/conditions`, { ...opts, validate: isValidConditionsResponse })
  return body.conditions
}

// 세션 시작 값(C2 4차): 시작 1회마다 새로 만든 무작위 값. 종료 전에 시작해 종료 뒤에 도착한 시작을 서버가 무효화하는 데만 쓴다.
const START_HEADER = 'X-MoveHome-Start'
const REVOKE_HEADER = 'X-MoveHome-Start-Revoke'

/** 살아 있는 서버 세션이 없으면 새로 시작한다(멱등). 저장하기 전에 부른다. */
export const startServerSession = (opts?: RequestOptions & { start?: string }) =>
  apiPostEmpty(BASE, { ...opts, headers: opts?.start ? { ...opts.headers, [START_HEADER]: opts.start } : opts?.headers })

/** 종료 전에 시작한 이 탭의 시작들을 무효화한다(쿠키의 세션은 건드리지 않는다). */
export const revokeSessionStarts = (starts: string[], opts?: RequestOptions) =>
  apiDelete(`${BASE}/starts`, { ...opts, headers: { ...opts?.headers, [REVOKE_HEADER]: starts.join(',') } })

/** 살아 있는 세션에만 저장된다. 그 사이 세션이 끝났으면 SESSION_EXPIRED 오류이며 저장되지 않는다. */
export const saveSessionConditions = (conditions: LivingConditions, opts?: RequestOptions) =>
  apiPut(`${BASE}/conditions`, conditions, { ...opts, responseType: 'no-content' })

export const deleteSessionConditions = (opts?: RequestOptions) => apiDelete(`${BASE}/conditions`, opts)

/** 서버 세션 전체(생활 조건·대화 맥락) 삭제. 서버가 끝낸 세션의 공개 식별자 목록을 돌려준다. */
export async function endServerSession(opts?: RequestOptions & { revoke?: string[] }): Promise<string[]> {
  let closed: string[] = []
  const revoke: Record<string, string> = opts?.revoke?.length ? { [REVOKE_HEADER]: opts.revoke.join(',') } : {}
  await apiDelete(BASE, { ...opts, headers: { ...opts?.headers, ...revoke }, onHeaders: (headers) => {
    closed = (headers.get(CLOSED_HEADER) ?? '').split(',').map((id) => id.trim()).filter(Boolean)
  } })
  return closed
}

const NOT_RETRYABLE = ['INVALID_INPUT', 'SESSION_EXPIRED', 'ABORTED', 'INVALID_RESPONSE', 'MOCK_UNAVAILABLE', 'NOT_IMPLEMENTED', 'FORBIDDEN']

/** 서버 원문 메시지 대신 코드별 고정 문구만 쓴다. 세션 요청은 같은 값을 다시 보내도 되므로(멱등) 나머지 오류는 수동 재시도를 허용한다. */
export function safeSessionError(error: unknown): ApiError {
  const code = error instanceof ApiError ? error.code : 'UNKNOWN'
  return new ApiError(error instanceof ApiError ? error.status : 0, code, fallbackMessage(code), !NOT_RETRYABLE.includes(code))
}
