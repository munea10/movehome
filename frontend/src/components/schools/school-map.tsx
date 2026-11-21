import { MapPin } from 'lucide-react'
import type { SchoolItem } from '@/api/types'
import { MapFrame } from '@/components/map/map-frame'
import { isUsable, makeProjection } from '@/lib/map-projection'
import { cn } from '@/lib/cn'

/**
 * 학교 위치 지도(FR-016).
 * 동네 추천 지도와 같은 예시 지도 틀(MapFrame)을 쓴다. 카카오맵 연동 시 이 컴포넌트의 props를 그대로 쓰는 MapView로 교체한다.
 * 마커 번호는 학교 목록의 번호와 같고, 위치를 모르는 학교는 지도에 그리지 않는다. Mock 응답에서만 표시한다.
 */
export type SchoolMapProps = {
  /** 목록에서의 번호(1부터)와 함께 넘긴다. 필터를 바꿔도 번호가 바뀌지 않는다. */
  schools: { number: number; school: SchoolItem }[]
  /** 검색한 위치. 모르면 생략 */
  origin?: { lat: number; lng: number } | null
  selectedId?: string
  onSelect: (id: string) => void
}

export function SchoolMap({ schools, origin, selectedId, onSelect }: SchoolMapProps) {
  const placed = schools.filter(({ school }) => isUsable(school.center))
  const project = makeProjection([origin, ...placed.map(({ school }) => school.center)])

  return (
    <MapFrame
      label="학교 예시 지도"
      legend={
        <>
          <span className="flex items-center gap-1"><MapPin className="size-3" /> 검색한 곳</span>
          <span className="flex items-center gap-1"><span className="grid size-3 place-items-center rounded-full bg-brand text-[8px] font-bold text-white">1</span> 학교</span>
        </>
      }
    >
      {isUsable(origin) && (
        <span style={project(origin)} className="absolute z-[5] grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-lg border-2 border-white bg-coral-50 text-coral-ink shadow-soft">
          <MapPin aria-hidden className="size-4" />
          <span className="sr-only">검색한 곳</span>
        </span>
      )}
      {placed.map(({ number, school }) => {
        const active = school.id === selectedId
        return (
          <button
            key={school.id}
            type="button"
            onClick={() => onSelect(school.id)}
            aria-pressed={active}
            aria-label={`${number}번 ${school.name} 선택`}
            style={project(school.center!)}
            className={cn(
              'absolute grid -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-[3px] border-white font-bold shadow-lift transition-all focus-visible:outline-brand',
              active ? 'z-10 size-11 bg-brand text-white' : 'z-[6] size-9 bg-white text-brand hover:scale-110',
            )}
          >
            {number}
          </button>
        )
      })}
    </MapFrame>
  )
}
