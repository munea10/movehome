import {
  ArrowRight, Baby, CalendarDays, Coffee, Dumbbell, Hospital, KeyRound, Library, RotateCcw, ShoppingCart,
  Store, TrainFront, Trees, User, Users, Ellipsis, CircleCheck, Info, type LucideIcon,
} from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import type { ApiError } from '@/api/errors'
import { isMockEnabledFor } from '@/api/mock-config'
import { ROUTES } from '@/app/routes'
import { AmountInput } from '@/components/conditions/amount-input'
import { EndSessionControl } from '@/components/session/end-session'
import { CheckboxCards, RadioCards } from '@/components/conditions/option-cards'
import { Button, buttonVariants } from '@/components/ui/button'
import { SessionInputGate } from '@/components/session-input-gate'
import { Field, Fieldset, inputClass } from '@/components/ui/field'
import { cn } from '@/lib/cn'
import {
  AGE_OPTIONS, DISTRICTS, FACILITY_OPTIONS, HOUSEHOLD_OPTIONS, HOUSING_OPTIONS,
  evaluateConditions, summarize, type ConditionErrors, type FieldName,
} from '@/lib/conditions'
import {
  ensureConditionsRestored, getConditionsState, resetConditions, retryRestore, retryServerDelete, saveConditions, subscribeConditions,
  toggleFacility, updateDraft,
} from '@/lib/conditions-store'
import { checkSession } from '@/lib/session'
import { canSuggest, suggestLocations, type LocationSuggestion } from '@/api/locations'

const HOUSEHOLD_ICONS: Record<string, LucideIcon> = { single: User, couple: Users, 'with-children': Baby, other: Ellipsis }
const HOUSING_ICONS: Record<string, LucideIcon> = { monthly: CalendarDays, jeonse: KeyRound }
const FACILITY_ICONS: Record<string, LucideIcon> = {
  'subway-area': TrainFront, mart: ShoppingCart, 'convenience-store': Store, park: Trees,
  hospital: Hospital, library: Library, gym: Dumbbell, cafe: Coffee,
}
const withIcons = <T extends { code: string }>(list: readonly T[], icons: Record<string, LucideIcon>) =>
  list.map((o) => ({ ...o, icon: icons[o.code] }))

const ERROR_ORDER: FieldName[] = ['workLocation', 'householdType', 'housingType', 'deposit', 'monthlyRent', 'jeonse', 'facilities']

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
      <h2 className="text-lg font-bold">{title}</h2>
      <div className="mt-5 space-y-6">{children}</div>
    </section>
  )
}

/** 코드를 알 수 없는 오류는 일반 안내만 붙인다(서버 원문은 쓰지 않음). */
const errorDetail = (error: ApiError | null) => (!error || error.code === 'UNKNOWN' ? '잠시 후 다시 시도해 주세요.' : error.message)

const STORAGE_TEXT = isMockEnabledFor('session')
  ? '개발용 예시 모드에서는 현재 탭에만 임시로 보관해요(서버 저장 아님). 새로고침하거나 30분 동안 사용하지 않으면 지워요.'
  : '서버의 임시 세션에 보관해서 새로고침해도 다시 불러와요. 30분 동안 사용하지 않거나 조건을 초기화하면 서버에서도 지워요.'

/** 생활 조건 입력 (FR-006, UC-006). 입력·검증 후 서버 세션에 임시 저장한다. */
export function ConditionsPage() {
  const {
    draft, saved, savedKey, notice, revision, restore, restoreError, saving, saveError, saveCount, deleteFailed,
  } = useSyncExternalStore(subscribeConditions, getConditionsState)
  const [attemptedRevision, setAttemptedRevision] = useState<number>()
  const statusRef = useRef<HTMLElement>(null)
  const formRef = useRef<HTMLFormElement>(null)
  const focusAfterSave = useRef<number | null>(null)
  const [suggestions, setSuggestions] = useState<LocationSuggestion[]>([])

  // 위치 자동완성(FR-006): 입력이 멈춘 뒤 한 번만 묻고, 이전 요청은 취소한다. 실패하면 후보 없이 직접 입력한다.
  useEffect(() => {
    const text = draft.workLocation
    if (!canSuggest(text)) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      suggestLocations(text, { signal: controller.signal }).then(setSuggestions, () => setSuggestions([]))
    }, 300)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [draft.workLocation])

  useLayoutEffect(() => {
    checkSession()
    ensureConditionsRestored()
  }, [])

  // 저장 요청이 서버에서 확인되면 저장 결과로 초점을 옮긴다.
  useEffect(() => {
    if (focusAfterSave.current !== null && saveCount > focusAfterSave.current) {
      focusAfterSave.current = null
      statusRef.current?.focus()
    }
  }, [saveCount])

  const evaluated = evaluateConditions(draft)
  const errors: ConditionErrors = attemptedRevision === revision && !evaluated.ok ? evaluated.errors : {}
  const errorCount = Object.keys(errors).length
  const unchanged = saved !== null && evaluated.ok && savedKey === JSON.stringify(evaluated.conditions)

  function focusField(name: FieldName) {
    const target = formRef.current?.querySelector<HTMLElement>(`[data-field="${name}"] input, [data-field="${name}"] select`)
    target?.focus({ preventScroll: true })
    const visibleTarget = target?.closest('label') ?? target
    visibleTarget?.scrollIntoView({ block: 'center' })
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    const before = getConditionsState().saveCount
    const result = saveConditions()
    if (result.ok) {
      if (result.changed) focusAfterSave.current = before
      return
    }
    if (getConditionsState().revision !== revision) return
    setAttemptedRevision(revision)
    const first = ERROR_ORDER.find((name) => result.errors[name])
    // 첫 오류 항목으로 이동해 바로 고칠 수 있게 한다.
    if (first) requestAnimationFrame(() => focusField(first))
  }

  function reset() {
    resetConditions()
    requestAnimationFrame(() => focusField('workLocation'))
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[820px] px-5 py-8 md:px-8 md:py-12">
        <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">생활 조건 입력</h1>
        <p className="mt-3 text-[15px] leading-relaxed text-ink-muted">
          동네 추천, 지원 혜택, 배출 안내에 함께 쓰는 조건이에요. {STORAGE_TEXT}
        </p>

        {(notice === 'idle' || notice === 'session-expired' || notice === 'restored') && (
          <p role="status" className="mt-5 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">
            {notice === 'idle'
              ? '30분 동안 사용하지 않아 입력한 조건을 지웠어요.'
              : notice === 'session-expired'
                ? '세션이 만료되어 저장했던 조건을 지웠어요. 다시 입력해 주세요.'
                : '이전에 저장한 조건을 불러왔어요.'}
          </p>
        )}
        {restore === 'loading' && (
          <p role="status" className="mt-5 text-sm text-ink-muted">저장한 조건이 있는지 확인하고 있어요…</p>
        )}
        {restore === 'error' && (
          <div role="alert" className="mt-5 flex flex-col gap-3 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm text-coral-ink sm:flex-row sm:items-center">
            <span>저장한 조건을 불러오지 못했어요. {errorDetail(restoreError)}</span>
            {restoreError?.retryable && (
              <Button type="button" variant="outline" size="sm" onClick={retryRestore} className="sm:ml-auto">다시 불러오기</Button>
            )}
          </div>
        )}

        <SessionInputGate>
        <form ref={formRef} onSubmit={submit} noValidate className="mt-6 space-y-4" aria-label="생활 조건 입력">
          {errorCount > 0 && (
            <p role="alert" className="flex items-start gap-2 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium text-coral-ink">
              입력을 확인해 주세요. 확인이 필요한 항목이 {errorCount}곳 있어요.
            </p>
          )}

          <Section title="어디로 출퇴근·통학하나요?">
            <Field name="workLocation" label="직장·학교 위치" required hint="가까운 역이나 동 이름을 입력해 주세요. 예: 서면역, 연산동" error={errors.workLocation}>
              <input
                id="cond-workLocation"
                type="text"
                value={draft.workLocation}
                onChange={(e) => updateDraft({ workLocation: e.target.value })}
                autoComplete="off"
                list="cond-workLocation-suggestions"
                placeholder="예: 서면역"
                aria-invalid={Boolean(errors.workLocation)}
                aria-required="true"
                aria-describedby={['cond-workLocation-hint', errors.workLocation ? 'cond-workLocation-error' : ''].filter(Boolean).join(' ')}
                className={cn(inputClass, errors.workLocation ? 'border-coral' : 'border-line-strong')}
              />
              <datalist id="cond-workLocation-suggestions">
                {(canSuggest(draft.workLocation) ? suggestions : []).map((s) => (
                  <option key={s.label} value={s.label}>{s.kind === 'station' ? `도시철도역${s.detail ? ` · ${s.detail}` : ''}` : '행정동'}</option>
                ))}
              </datalist>
            </Field>
          </Section>

          <Section title="가구와 주거 형태">
            <Fieldset name="householdType" legend="가구 형태" required error={errors.householdType}>
              <RadioCards
                name="householdType"
                required
                options={withIcons(HOUSEHOLD_OPTIONS, HOUSEHOLD_ICONS)}
                value={draft.householdType}
                onChange={(code) => updateDraft({ householdType: code })}
                columns="grid-cols-2 sm:grid-cols-4"
              />
            </Fieldset>
            <Fieldset name="housingType" legend="주거 형태" required error={errors.housingType}>
              <RadioCards
                name="housingType"
                required
                options={withIcons(HOUSING_OPTIONS, HOUSING_ICONS)}
                value={draft.housingType}
                onChange={(code) => updateDraft({ housingType: code as typeof draft.housingType })}
              />
            </Fieldset>
          </Section>

          <Section title="예산 (만원 단위)">
            {draft.housingType === '' && (
              <p className="flex items-start gap-2 text-sm text-ink-muted">
                <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
                주거 형태를 선택하면 필요한 예산 입력란이 나타나요.
              </p>
            )}
            {draft.housingType === 'monthly' && (
              <div className="grid gap-6 md:grid-cols-2">
                <AmountInput name="deposit" label="보증금 상한" hint="이 금액 이하로 찾아요." value={draft.deposit} error={errors.deposit} onChange={(v) => updateDraft({ deposit: v })} />
                <AmountInput name="monthlyRent" label="월세 상한" hint="한 달에 낼 수 있는 최대 금액이에요." value={draft.monthlyRent} error={errors.monthlyRent} onChange={(v) => updateDraft({ monthlyRent: v })} />
              </div>
            )}
            {draft.housingType === 'jeonse' && (
              <AmountInput name="jeonse" label="전세금 상한" hint="이 금액 이하로 찾아요." value={draft.jeonse} error={errors.jeonse} onChange={(v) => updateDraft({ jeonse: v })} />
            )}
          </Section>

          <Section title="선호 생활시설">
            <Fieldset name="facilities" legend="가까웠으면 하는 시설" required hint="여러 개 선택할 수 있어요." error={errors.facilities}>
              <CheckboxCards name="facilities" options={withIcons(FACILITY_OPTIONS, FACILITY_ICONS)} values={draft.facilities} onToggle={toggleFacility} />
              <p className="mt-2 text-[13px] text-ink-muted" aria-live="polite">{draft.facilities.length}개 선택</p>
            </Fieldset>
          </Section>

          <Section title="추가 정보">
            <Fieldset name="ageGroup" legend="연령대" required={false} hint="지원 혜택을 찾을 때 참고해요. 입력하지 않아도 돼요.">
              <div className="flex flex-wrap gap-2">
                {[{ code: '', label: '선택 안 함' }, ...AGE_OPTIONS].map((o) => (
                  <label key={o.code} className="relative cursor-pointer">
                    <input type="radio" name="ageGroup" checked={draft.ageGroup === o.code} onChange={() => updateDraft({ ageGroup: o.code })} className="peer sr-only" />
                    <span className="flex min-h-11 items-center rounded-full border border-line-strong bg-white px-4 text-sm text-ink-muted transition-colors hover:border-dusty peer-checked:border-brand peer-checked:bg-sky-50 peer-checked:font-semibold peer-checked:text-brand peer-focus-visible:outline-[3px] peer-focus-visible:outline-offset-2 peer-focus-visible:outline-brand">
                      {o.label}
                    </span>
                  </label>
                ))}
              </div>
            </Fieldset>
            <Field name="district" label="전입 예정 구·군" required={false} hint="지원 혜택을 찾을 때 참고해요. 입력하지 않아도 돼요.">
              <select
                id="cond-district"
                value={draft.district}
                onChange={(e) => updateDraft({ district: e.target.value })}
                aria-describedby="cond-district-hint"
                className={cn(inputClass, 'border-line-strong md:max-w-[280px]')}
              >
                <option value="">선택 안 함</option>
                {DISTRICTS.map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </Field>
          </Section>

          {saved && !unchanged && (
            <p role="status" className="rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
              저장하지 않은 변경사항이 있어요. 동네 추천이나 지원 혜택으로 이동하려면 현재 조건을 다시 저장해 주세요.
            </p>
          )}
          {saveError && (
            <p role="alert" className="rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium text-coral-ink">
              조건을 저장하지 못했어요. {errorDetail(saveError)} {saveError.retryable ? '‘조건 저장’을 다시 눌러 주세요.' : ''}
            </p>
          )}
          {deleteFailed && (
            <div role="alert" className="flex flex-col gap-3 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm text-coral-ink sm:flex-row sm:items-center">
              <span>화면의 조건은 지웠지만 서버에 저장된 조건을 지우지 못했어요. 30분이 지나면 서버에서도 자동으로 지워져요.</span>
              <Button type="button" variant="outline" size="sm" onClick={retryServerDelete} className="sm:ml-auto">서버에서 다시 지우기</Button>
            </div>
          )}
          <div className="flex flex-col gap-3 pt-2 sm:flex-row sm:items-center">
            <Button type="button" variant="outline" size="lg" onClick={reset} className="sm:w-auto">
              <RotateCcw aria-hidden className="size-4" /> 조건 초기화
            </Button>
            <Button type="submit" size="lg" disabled={unchanged || saving} className="sm:ml-auto sm:min-w-44">
              {saving ? '저장 중…' : unchanged ? (<><CircleCheck aria-hidden className="size-5" /> 저장됨</>) : '조건 저장'}
            </Button>
          </div>
          <p role="status" className="min-h-5 text-sm text-ink-muted">{notice === 'reset' ? '입력한 조건을 모두 지웠어요.' : ''}</p>
        </form>
        </SessionInputGate>
        <div className="mt-6">
          <EndSessionControl />
        </div>

        {saved && (
          <section
            ref={statusRef}
            tabIndex={-1}
            aria-labelledby="saved-title"
            className="mt-2 scroll-mt-24 rounded-card border border-sky bg-white p-5 shadow-soft focus-visible:outline-brand md:p-7"
          >
            <h2 id="saved-title" className="flex items-center gap-2 text-lg font-bold">
              <CircleCheck aria-hidden className="size-5 text-brand" /> {unchanged ? '조건을 저장했어요' : '마지막으로 저장한 조건'}
            </h2>
            <ul className="mt-4 flex flex-wrap gap-2" aria-label="저장한 조건">
              {summarize(saved).map((text) => (
                <li key={text} className="rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">{text}</li>
              ))}
            </ul>
            <p className="mt-4 flex items-start gap-2 text-sm leading-relaxed text-ink-muted">
              <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
              동네 추천은 저장한 조건 전체를 사용해요. 지원 혜택 화면에는 저장한 구·군, 연령대, 가구 형태가 자동으로 채워지고, 사진 배출 안내에는 저장한 구·군을 써요.{(isMockEnabledFor('neighborhoods') || isMockEnabledFor('benefits')) && ' 추천·혜택 결과는 개발용 예시 데이터예요.'}
            </p>
            {unchanged && (
              <div className="mt-4 flex flex-col gap-2 sm:flex-row">
                <Link to={ROUTES.neighborhoods.path} className={buttonVariants({ variant: 'outline', size: 'md' })}>
                  {ROUTES.neighborhoods.navLabel}
                  <ArrowRight aria-hidden className="size-4" />
                </Link>
                <Link to={ROUTES.benefits.path} className={buttonVariants({ variant: 'outline', size: 'md' })}>
                  {ROUTES.benefits.navLabel}
                  <ArrowRight aria-hidden className="size-4" />
                </Link>
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  )
}
