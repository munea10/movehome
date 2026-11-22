import { CheckCircle2, DatabaseZap, Info, Loader2, LogOut, ShieldAlert, ShieldCheck, XCircle } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { ADMIN_FIELD_MAX } from '@/api/admin'
import { ApiError, errorMessage } from '@/api/errors'
import type { AdminJob } from '@/api/types'
import { ROUTES } from '@/app/routes'
import { Button, buttonVariants } from '@/components/ui/button'
import { Field, inputClass } from '@/components/ui/field'
import { MockBadge } from '@/components/ui/mock-badge'
import { ADMIN_DATASETS, datasetName, EXCLUDED_DATASET_NOTE } from '@/lib/admin-datasets'
import {
  adminSignIn, adminSignOut, checkAdminIdle, getAdminState, leaveDenied, MAX_HISTORY, recheckJob, runSelectedJob, selectDataset,
  subscribeAdmin, type AdminNotice,
} from '@/lib/admin-store'
import { isMockEnabledFor } from '@/api/mock-config'
import { formatBaseDate } from '@/lib/benefit-format'
import { cn } from '@/lib/cn'

const NOTICE_TEXT: Record<Exclude<AdminNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 관리자 화면의 로그인 상태와 실행 기록을 지웠어요. 다시 로그인해 주세요.',
  'session-expired': '세션이 만료되어 관리자 화면의 로그인 상태와 실행 기록을 지웠어요. 다시 로그인해 주세요.',
  unauthorized: '인증이 풀렸거나 필요해요. 다시 로그인해 주세요.',
}
const KIND_TEXT = { structured: '정형 데이터 · DB 적재', document: '문서형 · 조각 분할·임베딩 후 벡터 DB 적재' } as const

const formatTime = (iso: string) =>
  new Intl.DateTimeFormat('ko-KR', {
    timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(new Date(iso))

/** 일반 이용자 화면과 구분되는 관리자 영역 표시줄 */
function AdminBar() {
  return (
    <div className="bg-ink text-white">
      <p className="mx-auto flex max-w-[900px] items-center gap-2 px-5 py-2.5 text-[13px] font-medium md:px-8">
        <ShieldCheck aria-hidden className="size-4 shrink-0" />
        관리자 전용 화면이에요. 일반 이용자 기능과 분리되어 있고, 메뉴에도 표시하지 않아요.
      </p>
    </div>
  )
}

function ModeNotice({ mock }: { mock: boolean }) {
  return mock ? (
    <p role="note" className="rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
      <strong className="font-semibold">개발용 예시 화면이에요.</strong> 화면 확인 전용이라 실제 로그인·권한 확인이 아니고, 실제 데이터 수집·색인·저장도 하지 않아요.
      실제 관리자 인증과 권한 검증은 서버에서 구현해요.
    </p>
  ) : (
    <p role="note" className="flex items-start gap-2 rounded-xl border border-line bg-white px-4 py-3 text-sm leading-relaxed text-ink-muted">
      <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
      관리자 인증과 권한은 서버가 확인해요. 서버에서 인증되지 않으면 이 화면의 기능을 사용할 수 없어요.
    </p>
  )
}

function LoginForm({ mock, signingIn, error, notice }: { mock: boolean; signingIn: boolean; error: ApiError | null; notice: AdminNotice }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [attempted, setAttempted] = useState(false)
  const userRef = useRef<HTMLInputElement>(null)
  const missing = attempted && (username.trim() === '' || password === '')

  function submit(event: FormEvent) {
    event.preventDefault()
    setAttempted(true)
    if (username.trim() === '' || password === '') return
    adminSignIn(username.trim(), password)
    setPassword('') // 비밀번호는 전송 뒤 화면에도 남기지 않는다.
    setAttempted(false)
    requestAnimationFrame(() => userRef.current?.focus({ preventScroll: true }))
  }

  const authFailed = error && (error.status === 401 || error.code === 'UNAUTHORIZED')

  return (
    <form onSubmit={submit} noValidate aria-label="관리자 로그인" className="rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
      <h2 className="text-lg font-bold">관리자 로그인</h2>
      <p className="mt-1 text-[13px] text-ink-muted">관리자 계정을 가진 팀원만 사용할 수 있어요. 일반 이용자는 로그인하지 않아도 모든 기능을 쓸 수 있어요.</p>
      {notice && <p role="status" className="mt-4 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>}
      {error && (
        <p role="alert" className="mt-4 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium text-coral-ink">
          {authFailed ? '아이디 또는 비밀번호가 올바르지 않아요.' : errorMessage(error)}
        </p>
      )}
      <div className="mt-5 grid gap-5 md:grid-cols-2">
        <Field name="adminUsername" label="아이디" required error={missing && username.trim() === '' ? '아이디를 입력해 주세요.' : undefined}>
          <input
            ref={userRef} id="cond-adminUsername" type="text" value={username} maxLength={ADMIN_FIELD_MAX} autoComplete="off" spellCheck={false}
            onChange={(e) => setUsername(e.target.value)} aria-required="true"
            className={cn(inputClass, missing && username.trim() === '' ? 'border-coral' : 'border-line-strong')}
          />
        </Field>
        <Field name="adminPassword" label="비밀번호" required error={missing && password === '' ? '비밀번호를 입력해 주세요.' : undefined}>
          <input
            id="cond-adminPassword" type="password" value={password} maxLength={ADMIN_FIELD_MAX} autoComplete="off"
            onChange={(e) => setPassword(e.target.value)} aria-required="true"
            className={cn(inputClass, missing && password === '' ? 'border-coral' : 'border-line-strong')}
          />
        </Field>
      </div>
      {mock && (
        <p className="mt-4 text-[13px] leading-relaxed text-sand-ink">
          예시 로그인: 계정을 확인하지 않아서 아무 값이나 입력하면 들어가져요. 비밀번호에 ‘인증실패’를 넣으면 로그인 실패 화면을 볼 수 있어요.
        </p>
      )}
      <div className="mt-6 flex">
        <Button type="submit" size="lg" disabled={signingIn} className="w-full sm:ml-auto sm:w-auto sm:min-w-40">
          {signingIn ? <><Loader2 aria-hidden className="size-4 animate-spin" /> 확인 중…</> : '로그인'}
        </Button>
      </div>
    </form>
  )
}

function Denied() {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-card border border-coral/40 bg-coral-50 p-6 md:p-8">
      <ShieldAlert aria-hidden className="size-7 text-coral-ink" />
      <h2 className="text-xl font-bold">접근할 수 없어요</h2>
      <p className="text-sm leading-relaxed text-ink-muted">관리자 권한이 확인되지 않아 데이터 관리 기능을 사용할 수 없어요. 권한이 필요하면 서비스 관리 담당 팀원에게 문의해 주세요.</p>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" onClick={leaveDenied}>로그인 화면으로</Button>
        <Link to="/" className={buttonVariants({ variant: 'ghost', size: 'sm' })}>홈으로</Link>
      </div>
    </div>
  )
}

function JobResult({ job, headingLevel: Heading = 'h3' }: { job: AdminJob; headingLevel?: 'h2' | 'h3' }) {
  const ok = job.status === 'succeeded'
  const baseDate = formatBaseDate(job.baseDate)
  return (
    <div className={cn('rounded-card border p-5', ok ? 'border-line bg-white' : 'border-coral/40 bg-coral-50')}>
      <div className="flex flex-wrap items-center gap-2">
        {ok ? <CheckCircle2 aria-hidden className="size-5 text-brand" /> : <XCircle aria-hidden className="size-5 text-coral-ink" />}
        <Heading className="text-base font-bold">{datasetName(job.dataset)} · {ok ? '갱신 성공' : '갱신 실패'}</Heading>
        {job.isMock === true && <MockBadge />}
      </div>
      <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-3">
        <div><dt className="font-semibold">처리 건수</dt><dd className="mt-0.5 text-ink-muted">{job.processedCount === null ? '확인 안 됨' : `${job.processedCount.toLocaleString('ko-KR')}건`}</dd></div>
        <div><dt className="font-semibold">완료 시각</dt><dd className="mt-0.5 text-ink-muted">{job.finishedAt ? formatTime(job.finishedAt) : '확인 안 됨'}</dd></div>
        <div><dt className="font-semibold">정보 기준일</dt><dd className="mt-0.5 text-ink-muted">{ok ? baseDate ?? '확인 안 됨' : '반영하지 않음'}</dd></div>
      </dl>
      {!ok && (
        <div className="mt-3 space-y-1 text-sm leading-relaxed">
          <p className="text-ink">데이터를 수집하는 중 오류가 발생했어요.{job.failureCode ? ` (사유 코드: ${job.failureCode})` : ''}</p>
          <p className={job.keptExistingData ? 'font-medium text-ink' : 'font-medium text-coral-ink'}>
            {job.keptExistingData
              ? '기존 데이터는 변경하지 않고 그대로 유지했어요.'
              : '기존 데이터가 유지됐는지 확인하지 못했어요. 서버 로그와 데이터 상태를 확인해 주세요.'}
          </p>
        </div>
      )}
      {job.isMock === true && <p className="mt-3 text-[13px] text-sand-ink">예시 결과예요. 실제로 데이터를 수집하거나 저장하지 않았어요.</p>}
    </div>
  )
}

function Console() {
  const { dataset, phase, current, runError, history } = useSyncExternalStore(subscribeAdmin, getAdminState)
  const headingRef = useRef<HTMLHeadingElement>(null)
  useEffect(() => { headingRef.current?.focus({ preventScroll: true }) }, [])
  const busy = phase !== 'idle'
  const selected = ADMIN_DATASETS.find((item) => item.id === dataset)
  const latest = !busy ? history[0] : undefined

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 ref={headingRef} tabIndex={-1} className="text-xl font-bold outline-none">데이터 갱신</h2>
          <p className="mt-1 text-[13px] text-ink-muted">데이터 종류를 고르면 수집·정제·색인 작업을 실행하고 결과를 확인해요.</p>
        </div>
        <Button variant="outline" size="sm" onClick={adminSignOut}><LogOut aria-hidden className="size-4" /> 로그아웃</Button>
      </div>

      <fieldset disabled={busy} className="min-w-0 rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
        <legend className="px-1 text-[15px] font-semibold">갱신할 데이터 종류</legend>
        <div className="mt-2 grid gap-3 md:grid-cols-2">
          {ADMIN_DATASETS.map((item) => (
            <label
              key={item.id}
              className={cn(
                'flex cursor-pointer gap-3 rounded-xl border p-4 transition-colors has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-brand',
                dataset === item.id ? 'border-brand bg-sky-50' : 'border-line-strong bg-white hover:border-dusty',
                busy && 'cursor-not-allowed opacity-70',
              )}
            >
              <input type="radio" name="admin-dataset" value={item.id} checked={dataset === item.id} onChange={() => selectDataset(item.id)} className="mt-1 size-4 shrink-0 accent-brand" />
              <span className="min-w-0 text-sm leading-relaxed">
                <span className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-ink">{item.name}</span>
                  <span className="rounded-md bg-sky-100 px-1.5 py-0.5 text-[11px] font-semibold text-brand">{item.dataId}</span>
                </span>
                <span className="block break-words text-ink-muted">{item.provider}</span>
                <span className="block text-[13px] text-ink-muted">갱신 주기: {item.cycle}</span>
                <span className="block text-[13px] text-ink-muted">{KIND_TEXT[item.kind]}</span>
              </span>
            </label>
          ))}
        </div>
        <p className="mt-3 text-[13px] leading-relaxed text-ink-muted">{EXCLUDED_DATASET_NOTE}</p>
      </fieldset>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Button size="lg" disabled={!selected || busy} onClick={runSelectedJob} className="sm:min-w-56">
          <DatabaseZap aria-hidden className="size-5" /> {phase === 'starting' ? '시작하는 중…' : '선택한 데이터 갱신 실행'}
        </Button>
        {!selected && <p className="text-sm text-ink-muted">갱신할 데이터 종류를 먼저 선택해 주세요.</p>}
        {selected && busy && <p className="text-sm text-ink-muted">작업이 끝날 때까지 다른 갱신을 실행할 수 없어요.</p>}
      </div>

      <section aria-labelledby="admin-progress" aria-busy={phase === 'starting' || phase === 'running'} className="space-y-3">
        <h2 id="admin-progress" className="text-lg font-bold">진행 상태와 결과</h2>
        <div aria-live="polite" className="space-y-3">
          {phase === 'starting' && (
            <p role="status" className="flex items-center gap-2 rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
              <Loader2 aria-hidden className="size-4 animate-spin" /> {selected ? datasetName(selected.id) : '선택한 데이터'} 갱신을 시작하고 있어요…
            </p>
          )}
          {(phase === 'running' || phase === 'stalled') && current && (
            <div role="status" className="rounded-xl border border-line bg-white p-4">
              <p className="flex items-center gap-2 text-sm font-semibold">
                {phase === 'running' && <Loader2 aria-hidden className="size-4 animate-spin text-brand" />}
                {datasetName(current.dataset)} · {current.status === 'queued' ? '대기 중' : '수집·색인 중'}
                {current.isMock === true && <MockBadge />}
              </p>
              <div aria-hidden className="mt-3 h-1.5 overflow-hidden rounded-full bg-sky-100">
                <div className={cn('h-full w-1/3 rounded-full bg-brand', phase === 'running' && 'animate-pulse')} />
              </div>
              <p className="mt-2 text-[13px] text-ink-muted">작업이 끝나면 결과가 표시돼요. 다른 화면으로 이동해도 진행 상태는 이 탭에 남아요. 새로고침하면 지워져요.</p>
            </div>
          )}
          {phase === 'stalled' && (
            <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-coral/40 bg-coral-50 p-4">
              <p className="text-sm font-semibold">작업 상태를 확인하지 못했어요.</p>
              <p className="text-sm text-ink-muted">{runError ? errorMessage(runError) : ''} 작업은 서버에서 계속 진행 중일 수 있어요.</p>
              <Button variant="outline" size="sm" onClick={recheckJob}>상태 다시 확인</Button>
            </div>
          )}
          {phase === 'idle' && runError && (
            <div role="alert" className="rounded-xl border border-coral/40 bg-coral-50 p-4 text-sm">
              <p className="font-semibold">갱신을 시작하지 못했어요.</p>
              <p className="mt-1 text-ink-muted">{errorMessage(runError)} {runError.retryable ? '실행 버튼을 다시 눌러 주세요.' : ''}</p>
            </div>
          )}
          {latest && <JobResult job={latest} headingLevel="h3" />}
          {!busy && !latest && !runError && <p className="rounded-xl border border-dashed border-line-strong bg-white p-5 text-sm text-ink-muted">아직 이 화면에서 실행한 갱신이 없어요.</p>}
        </div>
      </section>

      <section aria-labelledby="admin-history" className="space-y-3">
        <h2 id="admin-history" className="text-lg font-bold">이전 실행 기록</h2>
        <p className="text-[13px] leading-relaxed text-ink-muted">
          이 화면에서 실행한 기록만 최근 {MAX_HISTORY}건까지 임시로 보여 줘요(새로고침하거나 30분 동안 사용하지 않으면 지워져요). 서버의 수집 이력과 데이터 출처 기준일은 백엔드 연동 후 표시할 예정이에요.
        </p>
        {history.length <= 1 ? (
          <p className="text-sm text-ink-muted">이전 기록이 없어요.</p>
        ) : (
          <ul className="space-y-2">
            {history.slice(1).map((job) => (
              <li key={`${job.jobId}-${job.finishedAt}`} className="rounded-xl border border-line bg-white px-4 py-3 text-sm">
                <p className="flex flex-wrap items-center gap-2 font-semibold">
                  {datasetName(job.dataset)}
                  <span className={cn('rounded-md px-1.5 py-0.5 text-[11px]', job.status === 'succeeded' ? 'bg-sky-100 text-brand' : 'bg-coral-50 text-coral-ink')}>{job.status === 'succeeded' ? '성공' : '실패'}</span>
                  {job.isMock === true && <MockBadge />}
                </p>
                <p className="mt-1 text-[13px] text-ink-muted">
                  {job.processedCount === null ? '처리 건수 확인 안 됨' : `${job.processedCount.toLocaleString('ko-KR')}건`} · {job.finishedAt ? formatTime(job.finishedAt) : '완료 시각 확인 안 됨'}
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

/** UI-09 관리자 데이터 관리(FR-018, NFR-007). Mock 단계에서는 화면 검증용이며 실제 인증·수집을 하지 않는다. */
export function AdminPage() {
  const { auth, loginError, notice } = useSyncExternalStore(subscribeAdmin, getAdminState)
  const mock = isMockEnabledFor('admin')
  useLayoutEffect(() => { checkAdminIdle() }, [])

  return (
    <div className="bg-canvas">
      <AdminBar />
      <div className="mx-auto max-w-[900px] px-5 py-8 md:px-8 md:py-10">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">{ROUTES.admin.title}</h1>
          {mock && <MockBadge />}
        </div>
        <div className="mt-4"><ModeNotice mock={mock} /></div>
        <div className="mt-6">
          {auth === 'denied' ? <Denied /> : auth === 'signed-in' ? <Console /> : (
            <LoginForm mock={mock} signingIn={auth === 'signing-in'} error={loginError} notice={notice} />
          )}
        </div>
      </div>
    </div>
  )
}
