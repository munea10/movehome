import { Store, TrainFront } from 'lucide-react'
import type { LatLng, Neighborhood } from '@/api/types'
import { MapFrame } from '@/components/map/map-frame'
import { isUsable, makeProjection } from '@/lib/map-projection'
import { cn } from '@/lib/cn'

/**
 * 추천 동네 지도(FR-008).
 * 카카오맵 연동 시 이 컴포넌트의 props(동네 목록·선택 ID·선택 콜백)를 그대로 쓰는 MapView로 교체한다.
 * 지금은 공통 예시 지도 틀(MapFrame) 위에 마커를 놓으며, Mock 응답에서만 표시한다.
 */
export type NeighborhoodMapProps = {
  neighborhoods: Neighborhood[]
  selectedId?: string
  onSelect: (id: string) => void
}

export function NeighborhoodMap({ neighborhoods, selectedId, onSelect }: NeighborhoodMapProps) {
  const project = makeProjection(neighborhoods.flatMap((n) => [n.center, n.station?.center, ...(n.facilities ?? []).map((f) => f.center)]))
  const selected = neighborhoods.find((n) => n.id === selectedId)
  const station = selected?.station?.center
  const facilities = (selected?.facilities ?? []).filter((f) => isUsable(f.center))

  return (
    <MapFrame
      label="추천 동네 예시 지도"
      legend={
        <>
          <span className="flex items-center gap-1"><TrainFront className="size-3" /> 도시철도역</span>
          <span className="flex items-center gap-1"><Store className="size-3" /> 선호 시설</span>
        </>
      }
    >
      {isUsable(station) && selected?.station && (
        <span title={`${selected.station.name} (${selected.station.line})`} style={project(station)} className="absolute z-[5] grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-lg border-2 border-white bg-lavender-100 text-lavender-ink shadow-soft">
          <TrainFront aria-hidden className="size-4" />
          <span className="sr-only">{selected.station.name}</span>
        </span>
      )}
      {facilities.map((f, i) => (
        <span key={`${f.code}-${i}`} title={f.name} style={project(f.center as LatLng)} className="absolute z-[5] grid size-6 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-2 border-white bg-coral-50 text-coral-ink shadow-soft">
          <Store aria-hidden className="size-3.5" />
          <span className="sr-only">{f.name}</span>
        </span>
      ))}

      {neighborhoods.map((n) => {
        const active = n.id === selectedId
        return (
          <button
            key={n.id}
            type="button"
            onClick={() => onSelect(n.id)}
            aria-pressed={active}
            aria-label={`${n.rank}번 ${n.name} 선택`}
            style={project(n.center)}
            className={cn(
              'absolute grid -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-[3px] border-white font-bold shadow-lift transition-all focus-visible:outline-brand',
              active ? 'z-10 size-11 bg-brand text-white' : 'z-[6] size-9 bg-white text-brand hover:scale-110',
            )}
          >
            {n.rank}
          </button>
        )
      })}

    </MapFrame>
  )
}
