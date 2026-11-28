import { ArrowRight, Info, Pencil, Scale, Search } from 'lucide-react'
import { useLayoutEffect, useState, useSyncExternalStore } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { KakaoMarkerMap, type MapMarker } from '@/components/map/kakao-marker-map'
import { MapBoundary, MapUnavailable } from '@/components/map/map-frame'
import { NeighborhoodMap } from '@/components/neighborhoods/neighborhood-map'
import { NearbyPlaces } from '@/components/neighborhoods/nearby-places'
import { NeighborhoodCard } from '@/components/neighborhoods/neighborhood-card'
import { Button, buttonVariants } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState, ErrorState } from '@/components/ui/state-views'
import { evaluateConditions, summarize } from '@/lib/conditions'
import { ensureConditionsRestored, getConditionsState, subscribeConditions } from '@/lib/conditions-store'
import {
  conditionsKey, getNeighborhoodState, MAX_COMPARE, MIN_COMPARE, requestCompare, requestRecommendation, subscribeNeighborhoods, toggleCompare,
  type NeighborhoodNotice,
} from '@/lib/neighborhoods-store'
import { checkSession } from '@/lib/session'

const NOTICE_TEXT: Record<Exclude<NeighborhoodNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 추천 결과를 지웠어요.',
  'session-expired': '세션이 만료되어 추천 결과를 지웠어요.',
  'conditions-reset': '생활 조건을 초기화해서 이전 추천 결과를 지웠어요.',
}

/** 동네 추천과 지도(FR-007·008). 추천 점수 계산은 하지 않고 서버(현재는 Mock)가 준 결과를 보여 준다. */
export function NeighborhoodsPage() {
  const { status, result, error, notice, compareIds } = useSyncExternalStore(subscribeNeighborhoods, getNeighborhoodState)
  const { saved, draft, restore } = useSyncExternalStore(subscribeConditions, getConditionsState)
  const [selected, setSelected] = useState<string>()
  const [tooFewShown, setTooFewShown] = useState(false)
  const navigate = useNavigate()
  const restoring = !saved && restore === 'loading'

  useLayoutEffect(() => {
    checkSession()
    ensureConditionsRestored()
  }, [])

  const loading = status === 'loading'
  const items = result?.response.neighborhoods ?? []
  const isMock = result?.response.isMock === true
  const stale = result !== null && result.conditionsKey !== conditionsKey()
  // 저장하지 않은 입력 초안이 있으면 저장된 조건으로 추천한다는 점을 알린다.
  const draftEvaluated = evaluateConditions(draft)
  const draftDiffers = saved !== null && draftEvaluated.ok && JSON.stringify(draftEvaluated.conditions) !== JSON.stringify(saved)
  const activeId = items.find((n) => n.id === selected)?.id ?? items[0]?.id
  const active = items.find((n) => n.id === activeId)
  // 개발 전용: ?mock=map-error 로 지도 로딩 실패 화면을 확인한다. 실제 지도 연동 후에는 SDK 상태로 대체한다.
  const mapFailed = isMock && new URLSearchParams(window.location.search).get('mock') === 'map-error'
  const coverage = result?.response.coverage
  // 실제 지도: 추천 동네 번호 마커 + 선택한 동네의 가까운 역·선호 시설(검색 결과) 마커
  const markers: MapMarker[] = [
    ...items.map((n) => ({ id: n.id, position: n.center, label: String(n.rank), title: `${n.rank}위 ${n.district} ${n.name}`, kind: 'primary' as const })),
    ...(active?.station?.center ? [{ id: `station-${active.id}`, position: active.station.center, label: '역', title: `${active.station.name} (${active.station.line})`, kind: 'station' as const }] : []),
    ...(active?.facilities ?? []).filter((f) => f.center).map((f, i) => ({
      id: `facility-${active?.id}-${i}`, position: f.center!, label: '•', title: `${f.name}${f.distanceM !== null ? ` (직선 ${f.distanceM}m)` : ''}`, kind: 'facility' as const,
    })),
  ]

  function compareSelected() {
    const outcome = requestCompare()
    setTooFewShown(outcome.kind === 'too-few')
    if (outcome.kind === 'started' || outcome.kind === 'busy') navigate(ROUTES.compare.path)
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[1200px] px-5 py-8 md:px-8 md:py-12">
        <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">동네 추천</h1>
        <p className="mt-3 max-w-3xl text-[15px] leading-relaxed text-ink-muted">
          저장한 생활 조건으로 살펴볼 만한 동네 3곳을 추천 이유와 함께 보여 드려요. 추천 결과는 현재 탭에만 두고, 30분 동안 사용하지 않으면 지워요.
        </p>

        {notice && <p role="status" className="mt-5 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>}

        <section aria-labelledby="nb-conditions" className="mt-6 rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
          <h2 id="nb-conditions" className="text-lg font-bold">내 생활 조건</h2>
          {saved ? (
            <>
              <ul className="mt-3 flex flex-wrap gap-2" aria-label="저장한 생활 조건">
                {summarize(saved).map((text) => <li key={text} className="rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">{text}</li>)}
              </ul>
              {draftDiffers && (
                <p role="status" className="mt-3 text-[13px] text-ink-muted">생활 조건 화면에 저장하지 않은 변경이 있어요. 추천에는 저장한 조건만 사용해요.</p>
              )}
              <div className="mt-5 flex flex-col gap-3 sm:flex-row">
                <Link to={ROUTES.conditions.path} className={buttonVariants({ variant: 'outline', size: 'lg' })}>
                  <Pencil aria-hidden className="size-4" /> 조건 수정하기
                </Link>
                <Button size="lg" disabled={loading} onClick={requestRecommendation} className="sm:ml-auto sm:min-w-44">
                  <Search aria-hidden className="size-5" /> {loading ? '추천 찾는 중…' : result ? '다시 추천받기' : '동네 추천받기'}
                </Button>
              </div>
            </>
          ) : restoring ? (
            <p role="status" className="mt-3 text-sm text-ink-muted">저장한 생활 조건이 있는지 확인하고 있어요…</p>
          ) : (
            <div className="mt-3 flex flex-col items-start gap-3">
              <p className="flex items-start gap-2 text-sm leading-relaxed text-ink-muted">
                <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
                동네를 추천하려면 직장·학교 위치, 가구와 주거 형태, 예산, 선호 시설이 필요해요. 먼저 생활 조건을 입력하고 저장해 주세요.
              </p>
              <Link to={ROUTES.conditions.path} className={buttonVariants({ size: 'lg' })}>생활 조건 입력하기 <ArrowRight aria-hidden className="size-4" /></Link>
            </div>
          )}
        </section>

        <section aria-labelledby="nb-results" aria-busy={loading} className="mt-8">
          <h2 id="nb-results" className="text-xl font-bold">추천 결과</h2>
          <div aria-live="polite" className="mt-4 space-y-4">
            {status === 'idle' && !result && saved && <EmptyState text="‘동네 추천받기’를 누르면 결과가 여기에 표시돼요. 아직 추천하지 않았어요." />}
            {status === 'idle' && !result && !saved && !restoring && <EmptyState text="생활 조건을 저장하면 동네를 추천받을 수 있어요." />}
            {loading && (
              <div role="status" aria-label="동네를 찾는 중" className="grid gap-4 lg:grid-cols-2">
                <div aria-hidden className="h-72 animate-pulse rounded-card bg-white" />
                <div aria-hidden className="h-72 animate-pulse rounded-card bg-white" />
              </div>
            )}
            {status === 'error' && <ErrorState title="동네 추천을 불러오지 못했어요." error={error} onRetry={error?.retryable ? requestRecommendation : undefined} />}

            {result && (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold">추천에 쓴 조건</span>
                  {result.labels.map((label) => <span key={label} className="rounded-full border border-line bg-white px-3 py-1 text-[13px] text-ink-muted">{label}</span>)}
                  {isMock && <MockBadge />}
                </div>
                {isMock && (
                  <p className="rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
                    개발용 예시 데이터예요. 입력한 조건을 반영하지 않은 고정 결과이며 실제 추천·실거래가·위치가 아니에요.
                  </p>
                )}
                {coverage && coverage.complete === false && (
                  <div role="status" className="rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm leading-relaxed text-coral-ink">
                    <p className="font-semibold">일부 자료가 없어 완전한 추천이 아니에요.</p>
                    {coverage.notes.length > 0 && <ul className="mt-1 list-disc pl-5">{coverage.notes.map((note) => <li key={note}>{note}</li>)}</ul>}
                  </div>
                )}
                {stale && (
                  <p role="status" className="rounded-xl border border-line bg-white px-4 py-3 text-sm text-ink-muted">
                    생활 조건이 바뀌었어요. 아래 결과는 이전 조건의 결과이니 ‘다시 추천받기’를 눌러 주세요.
                  </p>
                )}
                {items.length === 0 ? (
                  <EmptyState text="조건에 맞는 동네를 찾지 못했어요. 예산이나 선호 시설을 조정한 뒤 다시 추천받아 보세요." />
                ) : (
                  <div className={stale ? 'opacity-70' : undefined}>
                    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
                      <div className="order-2 space-y-3 lg:order-1">
                        <ol className="flex flex-col gap-3" aria-label="추천 동네">
                          {items.map((n) => (
                            <NeighborhoodCard
                              key={n.id}
                              n={n}
                              selected={n.id === activeId}
                              onSelect={() => setSelected(n.id)}
                              comparing={compareIds.includes(n.id)}
                              compareDisabled={compareIds.length >= MAX_COMPARE}
                              onToggleCompare={() => toggleCompare(n.id)}
                            />
                          ))}
                        </ol>
                        <div className="rounded-card border border-line bg-white p-4">
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                            <p className="text-sm text-ink-muted">비교할 동네 {compareIds.length}곳 선택 ({MIN_COMPARE}~{MAX_COMPARE}곳)</p>
                            <Button variant="outline" onClick={compareSelected} className="sm:ml-auto">
                              <Scale aria-hidden className="size-4" /> 선택 동네 비교
                            </Button>
                          </div>
                          {tooFewShown && compareIds.length < MIN_COMPARE && (
                            <p role="alert" className="mt-2 text-sm font-medium text-coral-ink">비교하려면 2곳 이상 선택해 주세요. (최대 {MAX_COMPARE}곳)</p>
                          )}
                        </div>
                      </div>
                      <div className="order-1 space-y-3 lg:order-2">
                        {isMock && !mapFailed ? (
                          <MapBoundary>
                            <NeighborhoodMap neighborhoods={items} selectedId={activeId} onSelect={setSelected} />
                          </MapBoundary>
                        ) : isMock ? (
                          <MapUnavailable reason="failed" />
                        ) : (
                          <MapBoundary>
                            <KakaoMarkerMap label="추천 동네 지도" markers={markers} selectedId={activeId} onSelect={setSelected} />
                          </MapBoundary>
                        )}
                        {active && <NearbyPlaces n={active} />}
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      </div>
    </div>
  )
}
