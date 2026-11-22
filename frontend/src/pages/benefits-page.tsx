import { Info, RotateCcw, Search } from 'lucide-react'
import { useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { BenefitCard } from '@/components/benefits/benefit-card'
import { Button } from '@/components/ui/button'
import { Field, inputClass } from '@/components/ui/field'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState, ErrorState } from '@/components/ui/state-views'
import { FINAL_CHECK_NOTICE, filterLabels, sameFilter } from '@/lib/benefit-format'
import {
  FILTER_KEYS, getBenefitState, loadSavedFilter, missingFields, resetFilter, savedFilter, searchBenefits,
  subscribeBenefits, updateFilter, type BenefitNotice, type FilterKey,
} from '@/lib/benefits-store'
import { cn } from '@/lib/cn'
import { AGE_OPTIONS, DISTRICTS, HOUSEHOLD_OPTIONS } from '@/lib/conditions'
import { ensureConditionsRestored, getConditionsState, subscribeConditions } from '@/lib/conditions-store'
import { checkSession } from '@/lib/session'

const FIELD_LABEL: Record<FilterKey, string> = { district: '전입 예정 구·군', ageGroup: '연령대', householdType: '가구 형태' }
const MISSING_TEXT: Record<FilterKey, string> = {
  district: '전입 예정 구·군을 선택해 주세요.',
  ageGroup: '연령대를 선택해 주세요.',
  householdType: '가구 형태를 선택해 주세요.',
}
const NOTICE_TEXT: Record<Exclude<BenefitNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 조회 조건과 결과를 지웠어요.',
  'session-expired': '세션이 만료되어 조회 조건과 결과를 지웠어요.',
  'conditions-reset': '생활 조건을 초기화해서, 불러온 값과 이전 조회 결과를 지웠어요.',
  'conditions-changed': '저장된 생활 조건이 바뀌어 이전 조회 결과를 지웠어요. 다시 조회해 주세요.',
}

const selectOptions: Record<FilterKey, readonly { code: string; label: string }[]> = {
  district: DISTRICTS.map((d) => ({ code: d, label: d })),
  ageGroup: AGE_OPTIONS,
  householdType: HOUSEHOLD_OPTIONS,
}

/** 지원 혜택 목록(FR-010). 조건에 맞는 혜택 후보를 보여 줄 뿐 실제 지원 대상 여부는 판단하지 않는다. */
export function BenefitsPage() {
  const { filter, touched, status, result, error, notice, revision } = useSyncExternalStore(subscribeBenefits, getBenefitState)
  const { saved, restore } = useSyncExternalStore(subscribeConditions, getConditionsState)
  const [attemptedRevision, setAttemptedRevision] = useState<number>()
  const formRef = useRef<HTMLFormElement>(null)

  useLayoutEffect(() => {
    checkSession()
    // 새로고침 직후에도 서버 세션에 저장한 생활 조건으로 조회 조건을 채운다(직접 바꾼 항목은 그대로 둔다).
    ensureConditionsRestored()
  }, [])

  const loading = status === 'loading'
  const missing = attemptedRevision === revision ? missingFields(filter) : []
  const fromSaved = savedFilter()
  const hasSavedValue = FILTER_KEYS.some((key) => fromSaved[key] !== '')
  const canLoadSaved = hasSavedValue && FILTER_KEYS.some((key) => fromSaved[key] !== '' && (filter[key] !== fromSaved[key] || touched[key]))
  const stale = result !== null && !sameFilter(result.query, filter)
  const hasAnyInput = FILTER_KEYS.some((key) => filter[key] !== '') || result !== null || status !== 'idle'

  function submit(e?: FormEvent) {
    e?.preventDefault()
    const outcome = searchBenefits()
    if (outcome.kind !== 'missing') return
    setAttemptedRevision(getBenefitState().revision)
    const first = outcome.missing[0]
    requestAnimationFrame(() => {
      const target = formRef.current?.querySelector<HTMLElement>(`[data-field="${first}"] select`)
      target?.focus({ preventScroll: true })
      target?.scrollIntoView({ block: 'center' })
    })
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[1000px] px-5 py-8 md:px-8 md:py-12">
        <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">지원 혜택</h1>
        <p className="mt-3 text-[15px] leading-relaxed text-ink-muted">
          전입 예정 구·군, 연령대, 가구 형태를 고르면 관련 지원 혜택 후보를 보여 드려요. 이 화면의 조회 조건과 결과는 현재 탭에만 두고, 30분 동안 사용하지 않으면 지워요.
        </p>

        {notice && (
          <p role="status" className="mt-5 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>
        )}

        <form ref={formRef} onSubmit={submit} noValidate aria-label="지원 혜택 조회 조건" className="mt-6 rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
          <h2 className="text-lg font-bold">조회 조건</h2>
          {saved ? (
            <p className="mt-2 flex items-start gap-2 text-[13px] leading-relaxed text-ink-muted">
              <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
              저장한 생활 조건의 값을 자동으로 채웠어요. 비어 있는 항목은 직접 골라 주세요. 여기서 고른 값은 생활 조건에 저장되지 않고, 직접 바꾼 항목은 생활 조건이 바뀌어도 그대로 둬요.
            </p>
          ) : restore === 'loading' ? (
            <p role="status" className="mt-2 text-[13px] text-ink-muted">저장한 생활 조건이 있는지 확인하고 있어요…</p>
          ) : (
            <p className="mt-2 flex items-start gap-2 text-[13px] leading-relaxed text-ink-muted">
              <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
              <span>
                조회 조건은 이 화면에서 직접 고를 수 있어요.{' '}
                <Link to={ROUTES.conditions.path} className="font-semibold text-brand underline underline-offset-2">생활 조건 입력하기</Link>
              </span>
            </p>
          )}

          {missing.length > 0 && (
            <p role="alert" className="mt-4 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium text-coral-ink">
              혜택을 조회하려면 {missing.map((key) => FIELD_LABEL[key]).join(', ')}을(를) 선택해 주세요.
            </p>
          )}

          <div className="mt-5 grid gap-5 md:grid-cols-3">
            {FILTER_KEYS.map((key) => {
              const inherited = !touched[key] && filter[key] !== ''
              const hint = inherited ? '저장한 생활 조건 값이에요.' : undefined
              return (
                <Field key={key} name={key} label={FIELD_LABEL[key]} required hint={hint} error={missing.includes(key) ? MISSING_TEXT[key] : undefined}>
                  <select
                    id={`cond-${key}`}
                    value={filter[key]}
                    onChange={(e) => updateFilter({ [key]: e.target.value })}
                    aria-required="true"
                    aria-invalid={missing.includes(key)}
                    aria-describedby={[hint ? `cond-${key}-hint` : '', missing.includes(key) ? `cond-${key}-error` : ''].filter(Boolean).join(' ') || undefined}
                    className={cn(inputClass, missing.includes(key) ? 'border-coral' : 'border-line-strong')}
                  >
                    <option value="">선택해 주세요</option>
                    {selectOptions[key].map((o) => <option key={o.code} value={o.code}>{o.label}</option>)}
                  </select>
                </Field>
              )
            })}
          </div>

          <div className="mt-6 flex flex-col gap-3 sm:flex-row sm:items-center">
            <Button type="button" variant="outline" size="lg" onClick={resetFilter} disabled={!hasAnyInput}>
              <RotateCcw aria-hidden className="size-4" /> 조건 초기화
            </Button>
            {canLoadSaved && (
              <Button type="button" variant="ghost" size="lg" onClick={loadSavedFilter}>저장한 생활 조건 불러오기</Button>
            )}
            <Button type="submit" size="lg" disabled={loading} className="sm:ml-auto sm:min-w-44">
              <Search aria-hidden className="size-5" /> {loading ? '조회 중…' : '혜택 조회'}
            </Button>
          </div>
        </form>

        <section aria-labelledby="benefit-results" aria-busy={loading} className="mt-8">
          <h2 id="benefit-results" className="text-xl font-bold">조회 결과</h2>
          <div aria-live="polite" className="mt-4 space-y-4">
            {status === 'idle' && !result && (
              <EmptyState text="조건을 선택하고 ‘혜택 조회’를 눌러 주세요. 아직 조회하지 않았어요." />
            )}
            {loading && (
              <div role="status" aria-label="혜택을 조회하는 중" className="grid gap-4 md:grid-cols-2">
                {[0, 1, 2, 3].map((i) => <div key={i} aria-hidden className="h-44 animate-pulse rounded-card bg-white" />)}
              </div>
            )}
            {status === 'error' && (
              <ErrorState title="혜택을 불러오지 못했어요." error={error} onRetry={error?.retryable ? submit : undefined} />
            )}
            {result && (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold">조회한 조건</span>
                  {filterLabels(result.query).map((label) => (
                    <span key={label} className="rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">{label}</span>
                  ))}
                  {result.response.isMock === true && <MockBadge />}
                </div>
                {result.response.isMock === true && (
                  <p className="rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
                    개발용 예시 데이터예요. 입력한 조건을 반영하지 않은 고정 항목이며 실제 지원 혜택이 아니에요.
                  </p>
                )}
                {stale && (
                  <p role="status" className="rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
                    조건을 바꿨어요. 아래 결과는 이전 조건의 결과이니 ‘혜택 조회’를 다시 눌러 주세요.
                  </p>
                )}
                {result.response.isCityWideFallback && result.response.items.length > 0 && (
                  <p role="status" className="rounded-xl border border-line bg-sky-50 px-4 py-3 text-sm text-ink-muted">
                    {result.response.isMock ? '부산시 전체 대상 혜택으로 대체하는 경우의 예시예요.' : '조회한 조건에 맞는 혜택이 없어 부산시 전체 대상 혜택을 보여 드려요.'}
                  </p>
                )}
                {result.response.items.length === 0 ? (
                  <EmptyState text={stale ? '이전 조건의 조회 결과가 없어요. 현재 조건으로 다시 조회해 주세요.' : '조회한 조건으로 안내할 혜택을 찾지 못했어요. 조건을 바꿔 다시 조회하거나, 해당 구청·행정복지센터에 문의해 보세요.'} />
                ) : (
                  <>
                    <p className="text-sm text-ink-muted">혜택 {result.response.items.length}건</p>
                    <ul className={cn('grid gap-4 md:grid-cols-2', stale && 'opacity-70')}>
                      {result.response.items.map((item) => (
                        <BenefitCard key={item.id} item={item} isMock={result.response.isMock === true} />
                      ))}
                    </ul>
                  </>
                )}
              </>
            )}
            <p className="flex items-start gap-2 rounded-xl border border-line bg-white px-4 py-3 text-[13px] leading-relaxed text-ink-muted">
              <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
              {FINAL_CHECK_NOTICE} 이 화면의 결과는 참고용 후보이며 지원 대상임을 확정하지 않아요.
            </p>
          </div>
        </section>
      </div>
    </div>
  )
}
