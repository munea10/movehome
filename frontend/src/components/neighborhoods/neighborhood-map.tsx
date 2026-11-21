import { MapPinOff, Store, TrainFront } from 'lucide-react'
import { Component, type ReactNode } from 'react'
import type { LatLng, Neighborhood } from '@/api/types'
import { cn } from '@/lib/cn'

/**
 * 추천 동네 지도(FR-008).
 * 카카오맵 연동 시 이 컴포넌트의 props(동네 목록·선택 ID·선택 콜백)를 그대로 쓰는 MapView로 교체한다.
 * 지금은 외부 지도 없이 좌표를 평면에 투영한 '예시 지도'만 있고, Mock 응답에서만 표시한다.
 */
export type NeighborhoodMapProps = {
  neighborhoods: Neighborhood[]
  selectedId?: string
  onSelect: (id: string) => void
}

const isUsable = (p: LatLng | null | undefined): p is LatLng => !!p && Number.isFinite(p.lat) && Number.isFinite(p.lng)

/** 모든 동네·역·시설 좌표의 경계를 기준으로 투영해, 선택이 바뀌어도 마커 위치가 움직이지 않는다. */
function makeProjection(neighborhoods: Neighborhood[]) {
  const points = neighborhoods.flatMap((n) => [n.center, n.station?.center, ...(n.facilities ?? []).map((f) => f.center)]).filter(isUsable)
  const lats = points.map((p) => p.lat)
  const lngs = points.map((p) => p.lng)
  const minLat = Math.min(...lats), minLng = Math.min(...lngs)
  const spanLat = Math.max(Math.max(...lats) - minLat, 0.01)
  const spanLng = Math.max(Math.max(...lngs) - minLng, 0.01)
  // 가장자리에 마커가 잘리지 않도록 12~88% 안에 둔다.
  return (p: LatLng) => ({
    left: `${12 + ((p.lng - minLng) / spanLng) * 76}%`,
    top: `${88 - ((p.lat - minLat) / spanLat) * 76}%`,
  })
}

export function NeighborhoodMap({ neighborhoods, selectedId, onSelect }: NeighborhoodMapProps) {
  const project = makeProjection(neighborhoods)
  const selected = neighborhoods.find((n) => n.id === selectedId)
  const station = selected?.station?.center
  const facilities = (selected?.facilities ?? []).filter((f) => isUsable(f.center))

  return (
    <div className="relative h-[300px] overflow-hidden rounded-card border border-line bg-[#eef3f8] lg:h-[420px]" role="group" aria-label="추천 동네 예시 지도">
      <div aria-hidden className="absolute inset-0 bg-[linear-gradient(#dde6ef_1px,transparent_1px),linear-gradient(90deg,#dde6ef_1px,transparent_1px)] bg-[size:36px_36px]" />
      <div aria-hidden className="absolute -bottom-24 -right-16 h-64 w-80 rounded-[50%] bg-sky/50" />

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

      <p className="absolute left-3 top-3 max-w-[85%] rounded-lg bg-white/90 px-2.5 py-1.5 text-xs font-medium text-ink-muted backdrop-blur">
        예시 지도 (실제 지도 아님) · 카카오맵 연동 예정
      </p>
      <p aria-hidden className="absolute bottom-3 left-3 flex gap-3 rounded-lg bg-white/90 px-2.5 py-1.5 text-[11px] text-ink-muted backdrop-blur">
        <span className="flex items-center gap-1"><TrainFront className="size-3" /> 도시철도역</span>
        <span className="flex items-center gap-1"><Store className="size-3" /> 선호 시설</span>
      </p>
    </div>
  )
}

/** 지도를 쓸 수 없을 때(미연동·로딩 실패) 목록은 그대로 보여 주고 지도 영역만 안내한다(UC E1). */
export function MapUnavailable({ reason }: { reason: 'not-connected' | 'failed' }) {
  return (
    <div role="status" className="flex min-h-[160px] flex-col items-start justify-center gap-2 rounded-card border border-dashed border-line-strong bg-white p-6">
      <MapPinOff aria-hidden className="size-6 text-dusty" />
      <p className="font-semibold">{reason === 'failed' ? '지도를 불러오지 못했어요.' : '지도는 아직 연결되지 않았어요.'}</p>
      <p className="text-sm text-ink-muted">
        {reason === 'failed' ? '추천 목록과 주변 정보는 그대로 볼 수 있어요.' : '카카오맵 연동 후 추천 동네가 지도에 표시돼요. 지금은 목록으로 확인해 주세요.'}
      </p>
    </div>
  )
}

/** 지도 그리기 중 예외가 나도 목록 화면 전체가 무너지지 않게 한다. */
export class MapBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? <MapUnavailable reason="failed" /> : this.props.children
  }
}
