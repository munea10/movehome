import { ExternalLink, Info, RotateCcw, Search } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { safeHttpUrl } from '@/api/benefits'
import type { SchoolLevel } from '@/api/types'
import { KakaoMarkerMap, type MapMarker } from '@/components/map/kakao-marker-map'
import { MapBoundary, MapUnavailable } from '@/components/map/map-frame'
import { SchoolCard } from '@/components/schools/school-card'
import { SchoolMap } from '@/components/schools/school-map'
import { Button } from '@/components/ui/button'
import { Field, inputClass } from '@/components/ui/field'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState, ErrorState } from '@/components/ui/state-views'
import { formatBaseDate } from '@/lib/benefit-format'
import { cn } from '@/lib/cn'
import { radiusLabel, SCHOOL_LEVEL_LABEL, SCHOOL_LEVELS } from '@/lib/school-format'
import {
  expandSchoolSearch, getSchoolState, resetSchools, retrySchoolSearch, setSchoolDraft, submitSchoolSearch, subscribeSchools,
  type SchoolNotice,
} from '@/lib/schools-store'
import { checkSession } from '@/lib/session'

const NOTICE_TEXT: Record<Exclude<SchoolNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 입력한 주소와 조회 결과를 지웠어요.',
  'session-expired': '세션이 만료되어 입력한 주소와 조회 결과를 지웠어요.',
}

type Result = NonNullable<ReturnType<typeof getSchoolState>['result']>

/** 조회 결과: 필터, 학교 목록, 예시 지도, 출처. 선택·필터는 조회가 바뀌면 처음부터 시작한다(부모의 key). */
function Results({ result, onRefine }: { result: Result; onRefine: () => void }) {
  const { response, query, radiusM } = result
  const isMock = response.isMock === true
  const [selected, setSelected] = useState<string>()
  const [level, setLevel] = useState<'all' | SchoolLevel>('all')
  // 번호는 필터와 관계없이 목록 순서 그대로여서, 필터를 바꿔도 지도 마커 번호가 바뀌지 않는다.
  const numbered = response.schools.map((school, i) => ({ number: i + 1, school }))
  const shown = numbered.filter(({ school }) => level === 'all' || school.level === level)
  const active = shown.find(({ school }) => school.id === selected)
  // 개발 전용: ?mock=map-error 로 지도 로딩 실패 화면을 확인한다. 실제 지도 연동 후에는 SDK 상태로 대체한다.
  const mapFailed = isMock && new URLSearchParams(window.location.search).get('mock') === 'map-error'
  const expanded = radiusM === 5000
  const markers: MapMarker[] = [
    ...(response.location?.center ? [{ id: 'origin', position: response.location.center, label: '◎', title: `검색한 곳: ${response.location.label}`, kind: 'origin' as const }] : []),
    ...shown.filter(({ school }) => school.center).map(({ number, school }) => ({
      id: school.id, position: school.center!, label: String(number), title: `${number}번 ${school.name}`, kind: 'primary' as const,
    })),
  ]
  const coverage = response.coverage
  const coverageNote = coverage && coverage.unlocatedSchools > 0 && (
    <p role="note" className="rounded-xl border border-line bg-white px-4 py-3 text-sm leading-relaxed text-ink-muted">
      부산 초·중·고 {coverage.schoolsTotal.toLocaleString('ko-KR')}곳 중 {coverage.unlocatedSchools.toLocaleString('ko-KR')}곳은 위치를 확인하지 못해
      (주소 미확인 {coverage.addressMissing.toLocaleString('ko-KR')}곳 포함) 이 결과에 나오지 않을 수 있어요. 거리는 직선거리예요.
    </p>
  )

  const header = (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-sm font-semibold">조회 조건</span>
      <span className="max-w-full break-all rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">{query}</span>
      <span className="rounded-full border border-line bg-white px-3 py-1 text-[13px] text-ink-muted">반경 {radiusLabel(radiusM)}{expanded ? ' (넓혀서 조회)' : ''}</span>
      {isMock && <MockBadge />}
    </div>
  )
  const mockNote = isMock && (
    <p className="rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
      개발용 예시 데이터예요. 입력한 곳을 반영하지 않은 고정 목록이며 실제 학교·주소·거리가 아니에요.
    </p>
  )

  if (!response.locationFound) {
    return (
      <div className="space-y-4">
        {header}
        {mockNote}
        {coverageNote}
        <div role="alert" className="rounded-card border border-coral/40 bg-coral-50 p-5">
          <p className="font-semibold">입력한 곳을 찾지 못했어요.</p>
          <p className="mt-1 text-sm leading-relaxed text-ink-muted">동네 이름이나 도로명 주소를 다시 입력해 주세요. 예: 전포동, 부산진구 중앙대로 600</p>
          <Button variant="outline" size="sm" className="mt-3" onClick={onRefine}>다시 입력하기</Button>
        </div>
      </div>
    )
  }

  if (response.schools.length === 0) {
    return (
      <div className="space-y-4">
        {header}
        {mockNote}
        {coverageNote}
        {expanded ? (
          <EmptyState text="반경 5km 안에서도 학교를 찾지 못했어요. 다른 동네나 주소로 다시 찾아보거나 관할 교육지원청에 문의해 주세요." />
        ) : (
          <div role="status" className="rounded-card border border-line bg-white p-5">
            <p className="font-semibold">반경 2km 안에서 학교를 찾지 못했어요.</p>
            <p className="mt-1 text-sm leading-relaxed text-ink-muted">반경을 5km로 넓혀서 다시 찾아볼까요? 넓히면 통학하기 먼 학교도 함께 나올 수 있어요.</p>
            <div className="mt-4 flex flex-col gap-2 sm:flex-row">
              <Button onClick={expandSchoolSearch}>반경 5km로 넓혀 찾기</Button>
              <Button variant="outline" onClick={onRefine}>다른 곳으로 다시 입력</Button>
            </div>
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {header}
      {mockNote}
        {coverageNote}
      <div className="flex flex-wrap items-center gap-2">
        <p className="mr-1 text-sm text-ink-muted">학교 {response.schools.length}곳</p>
        <div role="group" aria-label="학교 종류 보기" className="flex flex-wrap gap-2">
          {(['all', ...SCHOOL_LEVELS] as const).map((value) => {
            const count = value === 'all' ? numbered.length : numbered.filter(({ school }) => school.level === value).length
            return (
              <button
                key={value}
                type="button"
                aria-pressed={level === value}
                onClick={() => setLevel(value)}
                className={cn('min-h-9 rounded-full border px-3.5 text-sm font-medium focus-visible:outline-brand', level === value ? 'border-brand bg-brand text-white' : 'border-line-strong bg-white text-ink-muted hover:border-dusty')}
              >
                {value === 'all' ? '전체' : SCHOOL_LEVEL_LABEL[value]} {count}
              </button>
            )
          })}
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <div className="order-2 lg:order-1">
          {shown.length === 0 ? (
            <EmptyState text="이 종류의 학교는 조회 결과에 없어요." />
          ) : (
            <ol className="flex flex-col gap-3" aria-label="학교 목록">
              {shown.map(({ number, school }) => (
                <SchoolCard key={school.id} school={school} number={number} selected={school.id === active?.school.id} onSelect={() => setSelected(school.id)} />
              ))}
            </ol>
          )}
        </div>
        <div className="order-1 space-y-3 lg:sticky lg:top-24 lg:order-2 lg:self-start">
          {isMock && !mapFailed ? (
            <MapBoundary subject="학교가" listHint="학교 목록은">
              <SchoolMap schools={shown} origin={response.location?.center} selectedId={active?.school.id} onSelect={setSelected} />
            </MapBoundary>
          ) : isMock ? (
            <MapUnavailable reason="failed" subject="학교가" listHint="학교 목록은" />
          ) : (
            // 실제 모드: 카카오맵 번호 마커(키 없음·실패 시 안내로 바뀌고 목록은 유지)
            <MapBoundary subject="학교가" listHint="학교 목록은">
              <KakaoMarkerMap label="학교 위치 지도" markers={markers} selectedId={active?.school.id} onSelect={setSelected} subject="학교가" listHint="학교 목록은" />
            </MapBoundary>
          )}
          {isMock && !mapFailed && !response.location?.center && (
            <p role="status" className="text-[13px] text-ink-subtle">검색한 곳의 위치를 알 수 없어 지도에 표시하지 않았어요.</p>
          )}
          {active && !active.school.center && (
            <p role="status" className="rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">{active.number}번 {active.school.name}: 위치 정보가 없어 지도에 표시할 수 없어요.</p>
          )}
        </div>
      </div>

      <section aria-label="데이터 출처" className="rounded-xl border border-line bg-white px-4 py-3 text-[13px] leading-relaxed text-ink-muted">
        <p className="font-semibold text-ink">출처</p>
        <ul className="mt-1 space-y-0.5">
          {response.sources.map((s, i) => {
            const link = safeHttpUrl(s.url)
            const date = formatBaseDate(s.baseDate)
            return (
              <li key={i}>
                {link ? (
                  <a href={link} target="_blank" rel="noopener noreferrer" aria-label={`${s.title} 원문 (새 탭에서 열림)`} className="inline-flex items-center gap-0.5 font-medium text-brand underline underline-offset-2">
                    {s.title}<ExternalLink aria-hidden className="size-3" />
                  </a>
                ) : (
                  s.title
                )}
                {' · '}{s.provider}{' · '}{date ?? '기준일 미확인'}
              </li>
            )
          })}
        </ul>
      </section>
    </div>
  )
}

/** 학교 정보 조회와 위치 지도(FR-015·016). 주소 검색·거리 계산은 하지 않고 서버(현재는 Mock)가 준 결과를 보여 준다. */
export function SchoolsPage() {
  const { draft, status, result, error, notice, revision } = useSyncExternalStore(subscribeSchools, getSchoolState)
  const [attempt, setAttempt] = useState<{ message: string; revision: number }>()
  const inputRef = useRef<HTMLInputElement>(null)

  useLayoutEffect(() => { checkSession() }, [])

  const loading = status === 'loading'
  const formError = attempt?.revision === revision ? attempt.message : undefined
  const hasAnyInput = draft !== '' || result !== null || status !== 'idle'
  const notFound = result !== null && !result.response.locationFound

  // 주소를 찾지 못했을 때는 입력칸으로 돌아가 바로 고칠 수 있게 한다(UC-005 E1).
  useEffect(() => {
    if (notFound) inputRef.current?.focus({ preventScroll: false })
  }, [notFound, result])

  function refine() {
    inputRef.current?.focus()
    inputRef.current?.select()
  }

  function submit(e?: FormEvent) {
    e?.preventDefault()
    const outcome = submitSchoolSearch()
    if (outcome.kind === 'invalid') {
      setAttempt({ message: outcome.message, revision: getSchoolState().revision })
      inputRef.current?.focus()
    }
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[1200px] px-5 py-8 md:px-8 md:py-12">
        <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">학교 정보</h1>
        <p className="mt-3 max-w-3xl text-[15px] leading-relaxed text-ink-muted">
          동네 이름이나 주소를 입력하면 반경 2km 안의 초·중·고등학교를 목록과 지도로 보여 드려요. 입력한 내용은 현재 탭에서 임시로 보관하고, 새로고침하거나 30분 동안 사용하지 않으면 지워요.
        </p>
        <p role="note" className="mt-4 flex max-w-3xl items-start gap-2 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium leading-relaxed text-coral-ink">
          <Info aria-hidden className="mt-0.5 size-4 shrink-0" />
          <span>실제 배정 학교는 관할 교육지원청에서 확인해야 해요. 이 화면은 입력한 곳 주변의 학교를 보여 줄 뿐, 학교 배정이나 순위를 알려 주지 않아요.</span>
        </p>

        {notice && <p role="status" className="mt-5 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>}

        <form onSubmit={submit} noValidate aria-label="학교 조회 조건" className="mt-6 rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
          <Field name="schoolQuery" label="동네 이름 또는 주소" required hint="예: 전포동, 부산진구 중앙대로 600 (부산 지역만 찾을 수 있어요)" error={formError}>
            <input
              id="cond-schoolQuery"
              ref={inputRef}
              type="text"
              value={draft}
              onChange={(e) => setSchoolDraft(e.target.value)}
              autoComplete="off"
              enterKeyHint="search"
              aria-required="true"
              aria-invalid={!!formError}
              aria-describedby={['cond-schoolQuery-hint', formError ? 'cond-schoolQuery-error' : ''].filter(Boolean).join(' ')}
              className={cn(inputClass, formError ? 'border-coral' : 'border-line-strong')}
            />
          </Field>
          <div className="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center">
            <Button type="button" variant="outline" size="lg" onClick={resetSchools} disabled={!hasAnyInput || loading}>
              <RotateCcw aria-hidden className="size-4" /> 입력 지우기
            </Button>
            <Button type="submit" size="lg" disabled={loading} className="sm:ml-auto sm:min-w-44">
              <Search aria-hidden className="size-5" /> {loading ? '찾는 중…' : '학교 찾기'}
            </Button>
          </div>
        </form>

        <section aria-labelledby="school-results" aria-busy={loading} className="mt-8">
          <h2 id="school-results" className="text-xl font-bold">조회 결과</h2>
          <div aria-live="polite" className="mt-4 space-y-4">
            {status === 'idle' && !result && <EmptyState text="동네 이름이나 주소를 입력하고 ‘학교 찾기’를 눌러 주세요. 아직 조회하지 않았어요." />}
            {loading && (
              <div role="status" aria-label="학교를 찾는 중" className="grid gap-4 lg:grid-cols-2">
                <div aria-hidden className="h-72 animate-pulse rounded-card bg-white" />
                <div aria-hidden className="h-72 animate-pulse rounded-card bg-white" />
              </div>
            )}
            {status === 'error' && <ErrorState title="학교 정보를 불러오지 못했어요." error={error} onRetry={error?.retryable ? retrySchoolSearch : undefined} />}
            {result && <Results key={`${result.query}|${result.radiusM}`} result={result} onRefine={refine} />}
          </div>
        </section>
      </div>
    </div>
  )
}
