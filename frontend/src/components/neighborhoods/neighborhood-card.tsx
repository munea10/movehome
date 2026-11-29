import { ExternalLink } from 'lucide-react'
import type { Neighborhood } from '@/api/types'
import { safeHttpUrl } from '@/api/benefits'
import { cn } from '@/lib/cn'
import { FACILITY_OPTIONS } from '@/lib/conditions'

const won = (v: number | null | undefined) => (v === null || v === undefined ? '자료 없음' : `${v.toLocaleString('ko-KR')}만원`)
const facilityLabel = (code: string) => FACILITY_OPTIONS.find((o) => o.code === code)?.label ?? code

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-canvas px-2.5 py-2">
      <dt className="text-[11px] text-ink-subtle">{label}</dt>
      <dd className={cn('mt-0.5 break-words text-sm font-semibold', value === '자료 없음' ? 'text-ink-subtle' : 'text-ink')}>{value}</dd>
    </div>
  )
}

/** 추천 동네 카드. 순위, 추천 이유, 주거비·역 거리·선호 시설 수, 출처를 보여 준다. 점수는 계산하지 않는다. */
export function NeighborhoodCard({
  n, selected, onSelect, comparing, compareDisabled, onToggleCompare,
}: {
  n: Neighborhood
  selected: boolean
  onSelect: () => void
  comparing: boolean
  compareDisabled: boolean
  onToggleCompare: () => void
}) {
  const counts = Object.entries(n.facilityCounts ?? {})
  return (
    <li className={cn('rounded-card border bg-white transition-all', selected ? 'border-dusty shadow-soft ring-2 ring-sky-100' : 'border-line')}>
      <button type="button" onClick={onSelect} aria-pressed={selected} className="w-full rounded-card p-5 text-left focus-visible:outline-brand">
        <span className="flex items-start gap-3">
          <span className={cn('grid size-8 shrink-0 place-items-center rounded-full text-sm font-bold', selected ? 'bg-brand text-white' : 'bg-sky-100 text-brand')}>{n.rank}</span>
          <span className="min-w-0 flex-1">
            <span className="block text-lg font-bold">
              {n.name} <span className="text-sm font-medium text-ink-subtle">{n.district}</span>
            </span>
            <span className="mt-1 block text-sm leading-relaxed text-ink-muted">{n.reason}</span>
            <dl className="mt-3 grid grid-cols-1 gap-2 min-[420px]:grid-cols-3">
              <Stat label="평균 월세" value={won(n.rent?.avgMonthly)} />
              <Stat label="평균 보증금" value={won(n.rent?.avgDeposit)} />
              <Stat label="가까운 역" value={n.station ? `${n.station.name} ${n.station.distanceM}m` : '자료 없음'} />
            </dl>
            {n.workplace && (
              <span className="mt-2 block text-[13px] text-ink-muted">
                {n.workplace.label}까지 직선 {n.workplace.distanceM >= 1000 ? `${(n.workplace.distanceM / 1000).toFixed(1)}km` : `${n.workplace.distanceM}m`}
                <span className="text-ink-subtle"> (실제 통근 시간이 아니에요)</span>
              </span>
            )}
            {n.rent?.complete === false && (
              <span className="mt-2 block text-[13px] text-coral-ink">
                일부 거래만 반영한 통계예요{n.rent.unlinkedTransactions ? `(행정동을 확정하지 못한 거래 ${n.rent.unlinkedTransactions.toLocaleString('ko-KR')}건 제외)` : ''}.
              </span>
            )}
            <span className="mt-3 block text-[13px] text-ink-muted">
              선호 시설{' '}
              {counts.length === 0 ? <span className="text-ink-subtle">자료 없음</span> : counts.map(([code, count]) => `${facilityLabel(code)} ${count}곳`).join(' · ')}
            </span>
          </span>
        </span>
      </button>
      <div className="flex flex-col gap-2 border-t border-line px-5 py-3 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-xs text-ink-subtle">
          출처:{' '}
          {n.sources.map((s, i) => {
            const link = safeHttpUrl(s.url)
            return (
              <span key={i}>
                {i > 0 && ', '}
                {link ? (
                  <a href={link} target="_blank" rel="noopener noreferrer" aria-label={`${s.title} 원문 (새 탭에서 열림)`} className="inline-flex items-center gap-0.5 font-medium text-brand underline underline-offset-2">
                    {s.title}<ExternalLink aria-hidden className="size-3" />
                  </a>
                ) : (
                  s.title
                )}
              </span>
            )
          })}
        </p>
        <label className={cn('flex min-h-11 cursor-pointer items-center gap-2 text-sm font-medium sm:min-h-0', compareDisabled && !comparing && 'cursor-not-allowed opacity-50')}>
          <input type="checkbox" checked={comparing} disabled={compareDisabled && !comparing} onChange={onToggleCompare} className="size-4 accent-brand" />
          비교에 담기
        </label>
      </div>
    </li>
  )
}
