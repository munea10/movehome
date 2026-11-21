import { ArrowLeft, Scale } from 'lucide-react'
import { useLayoutEffect, useState, useSyncExternalStore } from 'react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { CompareTable } from '@/components/neighborhoods/compare-table'
import { Button, buttonVariants } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState, ErrorState } from '@/components/ui/state-views'
import { cn } from '@/lib/cn'
import {
  conditionsKey, getNeighborhoodState, MAX_COMPARE, MIN_COMPARE, requestCompare, subscribeNeighborhoods, toggleCompare,
  type NeighborhoodNotice,
} from '@/lib/neighborhoods-store'
import { checkSession } from '@/lib/session'

const NOTICE_TEXT: Record<Exclude<NeighborhoodNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 추천·비교 결과를 지웠어요.',
  'session-expired': '세션이 만료되어 추천·비교 결과를 지웠어요.',
  'conditions-reset': '생활 조건을 초기화해서 이전 추천·비교 결과를 지웠어요.',
}

/** 동네 비교(FR-009, UC-003). 평균 실거래가·거리·시설 수 계산은 하지 않고 서버(현재는 Mock)가 준 값을 표로 보여 준다. */
export function NeighborhoodComparePage() {
  const { result, compare, compareIds, notice } = useSyncExternalStore(subscribeNeighborhoods, getNeighborhoodState)
  const [tooFewShown, setTooFewShown] = useState(false)

  useLayoutEffect(() => { checkSession() }, [])

  const items = result?.response.neighborhoods ?? []
  const selectedIds = items.filter((n) => compareIds.includes(n.id)).map((n) => n.id)
  const tooFew = selectedIds.length < MIN_COMPARE
  const loading = compare.status === 'loading'
  const isMock = compare.response?.isMock === true
  // 이전 조건의 추천 결과, 또는 표를 만든 뒤 선택이 바뀐 경우는 그대로 비교한 것처럼 보이지 않게 구분한다.
  const staleConditions = result !== null && result.conditionsKey !== conditionsKey()
  const selectionChanged = compare.ids.length !== selectedIds.length || compare.ids.some((id) => !selectedIds.includes(id))
  const shown = compare.status === 'success' && compare.response
    ? compare.ids.map((id) => compare.response!.neighborhoods.find((n) => n.id === id)).filter((n) => n !== undefined)
    : []

  function compareSelected() {
    const outcome = requestCompare()
    setTooFewShown(outcome.kind === 'too-few')
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[1000px] px-5 py-8 md:px-8 md:py-12">
        <Link to={ROUTES.neighborhoods.path} className={buttonVariants({ variant: 'ghost', size: 'sm', className: '-ml-3' })}>
          <ArrowLeft aria-hidden className="size-4" /> 추천 결과로 돌아가기
        </Link>
        <h1 className="mt-3 text-3xl font-bold tracking-[-0.02em] md:text-4xl">동네 비교</h1>
        <p className="mt-3 max-w-3xl text-[15px] leading-relaxed text-ink-muted">
          추천받은 동네 2~3곳을 골라 평균 전월세 실거래가, 가장 가까운 도시철도역까지의 거리, 선호 시설 수를 나란히 비교해 보세요. 선택한 내용은 현재 탭에서 임시로 보관하고, 새로고침하거나 30분 동안 사용하지 않으면 지워요.
        </p>

        {notice && <p role="status" className="mt-5 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>}

        {!result ? (
          <div className="mt-6 flex flex-col items-start gap-3 rounded-card border border-dashed border-line-strong bg-white p-8">
            <Scale aria-hidden className="size-7 text-dusty" />
            <p className="font-semibold">비교할 추천 결과가 없어요.</p>
            <p className="text-sm leading-relaxed text-ink-muted">동네 추천을 받은 뒤 비교할 동네를 2~3곳 선택해 주세요.</p>
            <Link to={ROUTES.neighborhoods.path} className={buttonVariants({ size: 'md' })}>동네 추천 보러 가기</Link>
          </div>
        ) : (
          <>
            {staleConditions && (
              <p role="status" className="mt-5 rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
                생활 조건이 바뀌었어요. 아래 동네는 이전 조건으로 추천받은 결과예요. 새 조건으로 비교하려면 추천 화면에서 ‘다시 추천받기’를 눌러 주세요.
              </p>
            )}

            <section aria-labelledby="compare-pick" className="mt-6 rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
              <h2 id="compare-pick" className="text-lg font-bold">비교할 동네 선택</h2>
              <p className="mt-1 text-[13px] text-ink-muted">추천 동네 중 {MIN_COMPARE}~{MAX_COMPARE}곳을 선택해 주세요. 지금 {selectedIds.length}곳 선택했어요.</p>
              <ul className="mt-4 grid gap-2 sm:grid-cols-3">
                {items.map((n) => {
                  const checked = compareIds.includes(n.id)
                  const blocked = !checked && compareIds.length >= MAX_COMPARE
                  return (
                    <li key={n.id}>
                      <label className={cn('flex min-h-12 cursor-pointer items-center gap-3 rounded-xl border px-4 py-2.5 text-sm', checked ? 'border-dusty bg-sky-50' : 'border-line bg-white', blocked && 'cursor-not-allowed opacity-50')}>
                        <input type="checkbox" checked={checked} disabled={blocked} onChange={() => toggleCompare(n.id)} className="size-4 shrink-0 accent-brand" />
                        <span className="min-w-0">
                          <span className="block font-semibold">{n.rank}. {n.name}</span>
                          <span className="block text-xs text-ink-subtle">{n.district}</span>
                        </span>
                      </label>
                    </li>
                  )
                })}
              </ul>
              {tooFew && tooFewShown && (
                <p role="alert" className="mt-3 text-sm font-medium text-coral-ink">비교하려면 2곳 이상 선택해 주세요. (최대 {MAX_COMPARE}곳)</p>
              )}
              <div className="mt-5 flex flex-col gap-3 sm:flex-row">
                <Link to={ROUTES.neighborhoods.path} className={buttonVariants({ variant: 'outline', size: 'lg' })}>추천 화면으로 돌아가기</Link>
                <Button size="lg" disabled={loading} onClick={compareSelected} className="sm:ml-auto sm:min-w-48">
                  <Scale aria-hidden className="size-5" /> {loading ? '비교하는 중…' : '선택 동네 비교하기'}
                </Button>
              </div>
            </section>

            <section aria-labelledby="compare-result" aria-busy={loading} className="mt-8">
              <h2 id="compare-result" className="text-xl font-bold">비교 결과</h2>
              <div aria-live="polite" className="mt-4 space-y-4">
                {compare.status === 'idle' && <EmptyState text="동네를 2곳 이상 선택하고 ‘선택 동네 비교하기’를 눌러 주세요. 아직 비교하지 않았어요." />}
                {loading && <div role="status" aria-label="동네를 비교하는 중" className="h-72 animate-pulse rounded-card bg-white" />}
                {compare.status === 'error' && compare.error?.status === 404 && (
                  <div role="alert" className="flex flex-col items-start gap-3 rounded-card border border-coral/40 bg-coral-50 p-6">
                    <p className="font-semibold">선택한 동네의 비교 정보를 찾지 못했어요.</p>
                    <p className="text-sm text-ink-muted">추천 결과가 바뀌었을 수 있어요. 추천 화면에서 ‘다시 추천받기’를 누른 뒤 다시 선택해 주세요.</p>
                    <Link to={ROUTES.neighborhoods.path} className={buttonVariants({ variant: 'outline', size: 'sm' })}>추천 화면으로 돌아가기</Link>
                  </div>
                )}
                {compare.status === 'error' && compare.error?.status !== 404 && (
                  <ErrorState
                    title="동네 비교 정보를 불러오지 못했어요."
                    error={compare.error}
                    onRetry={compare.error?.retryable && !tooFew ? compareSelected : undefined}
                  />
                )}
                {compare.status === 'success' && (
                  <>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold">비교한 동네</span>
                      {shown.map((n) => <span key={n.id} className="rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">{n.name}</span>)}
                      {isMock && <MockBadge />}
                    </div>
                    {isMock && (
                      <p className="rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
                        개발용 예시 데이터예요. 실제 실거래가·거리·시설 수가 아니에요.
                      </p>
                    )}
                    {selectionChanged && (
                      <p role="status" className="rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
                        선택한 동네가 바뀌었어요. 아래 표는 이전에 선택한 동네의 결과이니 ‘선택 동네 비교하기’를 다시 눌러 주세요.
                      </p>
                    )}
                    <div className={selectionChanged || staleConditions ? 'opacity-70' : undefined}>
                      <CompareTable items={shown} />
                    </div>
                    <p className="text-[13px] leading-relaxed text-ink-muted">‘자료 없음’은 해당 동네의 자료를 확인하지 못했다는 뜻이에요. 이 표는 참고용이며 어느 동네가 더 낫다고 판단하지 않아요.</p>
                  </>
                )}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  )
}
