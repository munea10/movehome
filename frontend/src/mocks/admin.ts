import { delay, http, HttpResponse, type HttpHandler } from 'msw'
import type { ApiErrorBody } from '@/api/errors'
import { ADMIN_FIELD_MAX, isAdminDataset } from '@/api/admin'
import type { AdminJob } from '@/api/types'
import { scenario } from './scenario'

// ⚠️ 개발용 예시. 실제 인증도, 실제 데이터 수집·색인도 아니다. 화면 상태(로그인 실패, 접근 거부, 진행·성공·실패) 확인 전용이다.
// - 로그인: 계정을 확인하지 않는다. 비밀번호에 '인증실패'가 들어 있을 때만 거부하고, 그 밖에는 모두 통과시킨다.
//   (실제 비밀번호·키를 코드에 두지 않는다. 실제 관리자 인증·권한 검증은 서버 단계에서 구현한다.)
// - 로그인 상태는 이 브라우저 탭의 메모리에만 있고 새로고침하면 사라진다.
// - 갱신 작업은 시간이 지나면 성공으로 바뀌는 고정 예시다. 화면 확인용: ?mock=job-fail → 실패(기존 데이터 유지),
//   ?mock=job-fail-unkept → 실패(유지 여부 불명), ?mock=job-status-error → 상태 조회 오류, ?mock=job-conflict → 409, ?mock=forbidden → 403.

const MOCK_STAGES = { queuedMs: 1200, runningMs: 3600 } // 시작 후 경과 시간에 따라 대기 → 실행 → 완료
let signedIn = false
let seq = 0
const jobs = new Map<string, { dataset: AdminJob['dataset']; startedAt: number; fail: 'none' | 'kept' | 'unkept' }>()

const failure = (status: number, code: ApiErrorBody['code'], retryable = false) =>
  HttpResponse.json<ApiErrorBody>({ code, message: '', retryable }, { status })

/** 로그인하지 않았거나 접근 거부 시나리오이면 응답을 돌려준다. 통과하면 null. */
function denied() {
  if (scenario() === 'forbidden') return failure(403, 'FORBIDDEN')
  if (!signedIn) return failure(401, 'UNAUTHORIZED')
  return null
}

function snapshot(id: string): AdminJob | null {
  const job = jobs.get(id)
  if (!job) return null
  const elapsed = Date.now() - job.startedAt
  const base = { isMock: true as const, jobId: id, dataset: job.dataset }
  if (elapsed < MOCK_STAGES.queuedMs) {
    return { ...base, status: 'queued', processedCount: null, finishedAt: null, baseDate: null, failureCode: null, keptExistingData: null }
  }
  if (elapsed < MOCK_STAGES.runningMs) {
    return { ...base, status: 'running', processedCount: null, finishedAt: null, baseDate: null, failureCode: null, keptExistingData: null }
  }
  const finishedAt = new Date(job.startedAt + MOCK_STAGES.runningMs).toISOString()
  if (job.fail !== 'none') {
    return { ...base, status: 'failed', processedCount: 0, finishedAt, baseDate: null, failureCode: 'SOURCE_UNAVAILABLE', keptExistingData: job.fail === 'kept' }
  }
  return { ...base, status: 'succeeded', processedCount: 128, finishedAt, baseDate: finishedAt.slice(0, 10), failureCode: null, keptExistingData: null }
}

const login = http.post('*/api/admin/login', async ({ request }) => {
  await delay(700)
  const body = (await request.json().catch(() => null)) as { username?: unknown; password?: unknown } | null
  const { username, password } = body ?? {}
  const valid = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length <= ADMIN_FIELD_MAX
  if (!valid(username) || !valid(password)) return failure(400, 'INVALID_INPUT')
  if (scenario() === 'forbidden') return failure(403, 'FORBIDDEN')
  if (scenario() === 'error') return failure(503, 'AI_UNAVAILABLE', true)
  if (password.includes('인증실패')) {
    signedIn = false
    return failure(401, 'UNAUTHORIZED')
  }
  signedIn = true
  return HttpResponse.json({ isMock: true, authenticated: true })
})

const start = http.post('*/api/admin/jobs', async ({ request }) => {
  await delay(500)
  const blocked = denied()
  if (blocked) return blocked
  const body = (await request.json().catch(() => null)) as { dataset?: unknown } | null
  if (!isAdminDataset(body?.dataset)) return failure(400, 'INVALID_INPUT')
  if (scenario() === 'job-conflict') return failure(409, 'CONFLICT')
  if (scenario() === 'error') return failure(503, 'AI_UNAVAILABLE', true)
  const id = `mock-job-${++seq}`
  const s = scenario()
  jobs.set(id, { dataset: body.dataset, startedAt: Date.now(), fail: s === 'job-fail' ? 'kept' : s === 'job-fail-unkept' ? 'unkept' : 'none' })
  return HttpResponse.json(snapshot(id), { status: 202 })
})

const status = http.get('*/api/admin/jobs/:id', async ({ params }) => {
  await delay(300)
  const blocked = denied()
  if (blocked) return blocked
  if (scenario() === 'job-status-error') return failure(503, 'AI_UNAVAILABLE', true)
  const job = snapshot(String(params.id))
  if (!job) return failure(404, 'NOT_FOUND')
  return HttpResponse.json(job)
})

// 데이터 종류별 상태·피드백 집계·로그아웃(예시). 실제 수집 이력이 아니며 모두 '실행 기록 없음'으로 보여 준다.
const MOCK_DATASETS = [
  ['benefits', 'DATA-01', '공공서비스(혜택) 정보', 'structured', '주 1회'], ['rent', 'DATA-02', '아파트 전월세 실거래가', 'structured', '월 1회'],
  ['stations', 'DATA-03', '도시철도 역정보', 'structured', '노선 변경 시'], ['waste', 'DATA-04', '생활쓰레기 배출정보', 'structured', '원천 자료 갱신 시'],
  ['schools', 'DATA-05', '학교 기본정보', 'structured', '학기별 1회'], ['documents', 'DATA-07', '정착 안내 문서', 'document', '승인된 문서 갱신 시'],
  ['rent_csv', 'DATA-02-CSV', '전월세 실거래가 CSV(내부 검증용)', 'structured', '수동 내려받기'], ['admin_dongs', 'ADM-01', '행정동 코드·경계', 'structured', '변경 시'],
  ['benefits_index', 'DATA-01', '혜택 근거 색인(벡터, 새 후보 컬렉션)', 'index', '혜택 갱신 후 수동'], ['documents_index', 'DATA-07', '정착 문서 색인(벡터)', 'index', '승인 문서 갱신 후 수동'],
] as const

const datasets = http.get('*/api/admin/datasets', async () => {
  await delay(300)
  const blocked = denied()
  if (blocked) return blocked
  return HttpResponse.json({
    isMock: true, schedulerEnabled: false,
    items: MOCK_DATASETS.map(([dataset, dataId, name, kind, cycle]) => ({
      dataset, dataId, name, kind, cycle, runnable: true, unavailableReason: null, unavailableText: null, status: 'never', lastJob: null,
      lastSuccessAt: null, lastProcessedCount: null, sourceBaseDate: null, sourceCollectedAt: null,
      schedule: { automatic: false, enabled: false, policy: '(예시) 예약 정책은 서버 설정으로 정해요.', nextRunAt: null, lastRun: null },
    })),
  })
})

const feedbackSummary = http.get('*/api/admin/feedback', async () => {
  await delay(300)
  const blocked = denied()
  if (blocked) return blocked
  return HttpResponse.json({ isMock: true, helpful: 0, notHelpful: 0, byKind: [] })
})

const logout = http.post('*/api/admin/logout', async () => {
  signedIn = false
  return new HttpResponse(null, { status: 204 })
})

export const adminHandlers: HttpHandler[] = [login, logout, datasets, feedbackSummary, start, status]
