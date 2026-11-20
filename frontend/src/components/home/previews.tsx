import { ArrowRight, Info, TrainFront } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { BenefitListResponse, Neighborhood, RecommendResponse } from '@/api/types'
import { ROUTES } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState } from '@/components/ui/state-views'
import { cn } from '@/lib/cn'
import { benefitPreview, neighborhoodPreview } from './preview-data'
import { SectionHeading } from './section-heading'

const facilityTotal = (n: Neighborhood) =>
  n.facilityCounts ? Object.values(n.facilityCounts).reduce((a, b) => a + b, 0) : null

// 가짜 지도 전용 마커 위치(%). 실제 지도(카카오맵)는 center{lat,lng}를 사용한다.
const MOCK_MAP_POSITIONS = [
  { x: 34, y: 38 },
  { x: 62, y: 24 },
  { x: 52, y: 66 },
]

const won = (v: number | null) => (v === null ? '자료 없음' : `${v.toLocaleString('ko-KR')}만원`)

export function Previews() {
  return (
    <div className="bg-canvas">
      <section aria-labelledby="nb-preview" className="mx-auto max-w-[1200px] px-5 py-16 md:px-8 md:py-20">
        <SectionHeading
          id="nb-preview"
          eyebrow="동네 추천 미리보기"
          title="조건에 맞는 동네를 찾아드려요"
          action={
            <Link to={ROUTES.conditions.path} className={buttonVariants({ variant: 'primary' })}>
              내 조건으로 추천받기 <ArrowRight aria-hidden className="size-4" />
            </Link>
          }
        />
        <NeighborhoodPanel
          response={neighborhoodPreview}
          conditionLabels={['서면역 출근', '월세', '1인 가구', '도시철도역·대형마트 선호']}
        />
      </section>

      <section aria-labelledby="bf-preview" className="mx-auto max-w-[1200px] px-5 pb-16 md:px-8 md:pb-24">
        <SectionHeading
          id="bf-preview"
          eyebrow="지원 혜택 미리보기"
          title="놓치기 쉬운 부산 지원 혜택"
          description="구·군, 연령대, 가구 형태를 알려주시면 맞는 혜택을 골라드려요."
          action={
            <Link to={ROUTES.benefits.path} className={buttonVariants({ variant: 'outline' })}>
              혜택 전체 보기 <ArrowRight aria-hidden className="size-4" />
            </Link>
          }
        />
        <div className="mt-6">
          <BenefitList response={benefitPreview} conditionLabels={['해운대구', '19~34세', '1인 가구']} />
        </div>
      </section>
    </div>
  )
}
export function NeighborhoodPanel({
  response,
  conditionLabels = [],
}: {
  response: RecommendResponse
  conditionLabels?: string[]
}) {
  const items = response.neighborhoods
  const isMock = response.isMock === true

  return (
    <>
      {(isMock || conditionLabels.length > 0) && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          {isMock && <MockBadge />}
          {conditionLabels.map((label) => (
            <span key={label} className="rounded-full border border-line bg-white px-3 py-1 text-[13px] text-ink-muted">
              {label}
            </span>
          ))}
        </div>
      )}
      <div className="mt-6">
        {items.length === 0 ? (
          <EmptyState text="조건에 맞는 동네를 찾지 못했어요. 예산 조건을 조정해 보세요." />
        ) : (
          <NeighborhoodResults items={items} showExampleMap={isMock} />
        )}
      </div>
    </>
  )
}

function NeighborhoodResults({ items, showExampleMap }: { items: Neighborhood[]; showExampleMap: boolean }) {
  const [selectedId, setSelectedId] = useState<string>()
  const active = items.find((item) => item.id === selectedId)?.id ?? items[0]?.id

  return (
    <div className={cn('grid gap-4', showExampleMap && 'lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]')}>
      <ol className="flex flex-col gap-3" aria-label="추천 동네">
        {items.map((n) => {
          const selected = n.id === active
          return (
            <li key={n.id}>
              <button
                type="button"
                onClick={() => setSelectedId(n.id)}
                aria-pressed={selected}
                className={cn(
                  'w-full rounded-card border bg-white p-5 text-left transition-all',
                  selected ? 'border-dusty shadow-soft ring-2 ring-sky-100' : 'border-line hover:border-dusty',
                )}
              >
                <div className="flex items-start gap-3">
                  <span className={cn('grid size-8 shrink-0 place-items-center rounded-full text-sm font-bold', selected ? 'bg-brand text-white' : 'bg-sky-100 text-brand')}>
                    {n.rank}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="text-lg font-bold">
                      {n.name} <span className="text-sm font-medium text-ink-subtle">{n.district}</span>
                    </p>
                    <p className="mt-1 text-sm leading-relaxed text-ink-muted">{n.reason}</p>
                    <dl className="mt-3 grid grid-cols-3 gap-2 text-sm">
                      <Stat label="평균 월세" value={won(n.rent?.avgMonthly ?? null)} />
                      <Stat
                        label="가까운 역"
                        value={n.station ? `${n.station.name} ${n.station.distanceM}m` : '자료 없음'}
                      />
                      <Stat label="선호 시설" value={facilityTotal(n) === null ? '자료 없음' : `${facilityTotal(n)}곳`} />
                    </dl>
                  </div>
                </div>
              </button>
            </li>
          )
        })}
      </ol>
      {showExampleMap && <MapMock items={items} active={active} onSelect={setSelectedId} />}
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-canvas px-2.5 py-2">
      <dt className="text-[11px] text-ink-subtle">{label}</dt>
      <dd className={cn('mt-0.5 font-semibold', value === '자료 없음' ? 'text-ink-subtle' : 'text-ink')}>{value}</dd>
    </div>
  )
}

/** 실제 지도가 아님을 명시한 Mock 지도. 카카오맵 연동 시 MapView 컴포넌트로 교체한다. */
function MapMock({ items, active, onSelect }: { items: Neighborhood[]; active?: string; onSelect: (id: string) => void }) {
  return (
    <div className="relative min-h-[300px] overflow-hidden rounded-card border border-line bg-[#eef3f8] lg:min-h-full">
      <div aria-hidden className="absolute inset-0 bg-[linear-gradient(#dde6ef_1px,transparent_1px),linear-gradient(90deg,#dde6ef_1px,transparent_1px)] bg-[size:36px_36px]" />
      <div aria-hidden className="absolute -bottom-24 -right-16 h-64 w-80 rounded-[50%] bg-sky/50" />
      <div aria-hidden className="absolute left-[10%] top-[52%] h-1.5 w-[70%] -rotate-12 rounded-full bg-white/90" />
      <div aria-hidden className="absolute left-[40%] top-[8%] h-[80%] w-1.5 rotate-[18deg] rounded-full bg-white/90" />

      {items.map((n, i) => {
        const selected = n.id === active
        const pos = MOCK_MAP_POSITIONS[i % MOCK_MAP_POSITIONS.length]
        return (
          <button
            key={n.id}
            type="button"
            onClick={() => onSelect(n.id)}
            aria-label={`${n.rank}번 ${n.name} 선택`}
            style={{ left: `${pos.x}%`, top: `${pos.y}%` }}
            className={cn(
              'absolute grid -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-[3px] border-white font-bold shadow-lift transition-all',
              selected ? 'z-10 size-11 bg-brand text-white' : 'size-9 bg-white text-brand hover:scale-110',
            )}
          >
            {n.rank}
          </button>
        )
      })}

      <div className="absolute left-3 top-3 flex items-center gap-1.5 rounded-lg bg-white/90 px-2.5 py-1.5 text-xs font-medium text-ink-muted backdrop-blur">
        <TrainFront aria-hidden className="size-3.5" />
        지도 미리보기 (Mock) · 카카오맵 연동 예정
      </div>
    </div>
  )
}

export function BenefitList({
  response,
  conditionLabels = [],
}: {
  response: BenefitListResponse
  conditionLabels?: string[]
}) {
  const { items } = response
  const isMock = response.isMock === true
  if (items.length === 0) {
    return <EmptyState text="조건에 맞는 혜택이 없어요. 부산 전체 대상 혜택을 확인해 보세요." />
  }

  return (
    <div className="overflow-hidden rounded-card border border-line bg-white">
      {(isMock || conditionLabels.length > 0) && (
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-4">
          {isMock && <MockBadge />}
          {conditionLabels.map((label) => (
            <span key={label} className="rounded-full bg-sky-50 px-3 py-1 text-[13px] font-medium text-brand">
              {label}
            </span>
          ))}
        </div>
      )}
      <ul className="divide-y divide-line">
        {items.map((b) => (
          <li key={b.id}>
            <Link to={ROUTES.benefits.path} className="group flex flex-col gap-3 px-5 py-5 transition-colors hover:bg-sky-50/60 md:flex-row md:items-center md:gap-6">
              <span
                className={cn(
                  'w-fit shrink-0 rounded-lg px-2.5 py-1 text-center text-xs font-semibold md:w-24',
                  b.level === 'city' ? 'bg-sky-100 text-brand' : 'bg-lavender-100 text-lavender-ink',
                )}
              >
                {b.agency}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-[17px] font-bold">{b.title}</span>
                <span className="mt-1 block text-sm leading-relaxed text-ink-muted">
                  {b.target} · {b.summary}
                </span>
              </span>
              <span className="flex items-center gap-1 text-sm font-semibold text-brand">
                상세 보기 <ArrowRight aria-hidden className="size-4 transition-transform group-hover:translate-x-0.5" />
              </span>
            </Link>
          </li>
        ))}
      </ul>
      <p className="flex items-start gap-2 border-t border-line bg-canvas px-5 py-3.5 text-[13px] text-ink-muted">
        <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
        자격 충족 여부는 소관 기관에서 최종 확인해야 해요.
      </p>
    </div>
  )
}
