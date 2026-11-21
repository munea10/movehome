import { MapPin, TrainFront } from 'lucide-react'
import type { Neighborhood } from '@/api/types'

/** 선택한 동네의 인근 도시철도역·선호 시설을 글로 보여 준다(FR-008). 지도를 쓸 수 없어도 같은 정보를 볼 수 있다. */
export function NearbyPlaces({ n }: { n: Neighborhood }) {
  const facilities = n.facilities ?? []
  return (
    <section aria-label={`${n.name} 주변 정보`} aria-live="polite" className="rounded-card border border-line bg-white p-5">
      <h3 className="font-bold">{n.rank}번 {n.name} 주변</h3>
      <ul className="mt-3 space-y-2 text-sm">
        <li className="flex items-start gap-2">
          <TrainFront aria-hidden className="mt-0.5 size-4 shrink-0 text-lavender-ink" />
          {n.station ? (
            <span>
              {n.station.name} ({n.station.line}) · {n.station.distanceM}m
              {!n.station.center && <span className="text-ink-subtle"> · 위치 미확인</span>}
            </span>
          ) : (
            <span className="text-ink-subtle">가까운 도시철도역 자료 없음</span>
          )}
        </li>
        {facilities.length === 0 && <li className="pl-6 text-ink-subtle">표시할 선호 시설 위치 자료가 없어요.</li>}
        {facilities.map((f, i) => (
          <li key={i} className="flex items-start gap-2">
            <MapPin aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
            <span>
              {f.name}{f.distanceM !== null && ` · ${f.distanceM}m`}
              {!f.center && <span className="text-ink-subtle"> · 위치 미확인</span>}
            </span>
          </li>
        ))}
      </ul>
    </section>
  )
}
