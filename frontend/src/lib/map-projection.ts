import type { LatLng } from '@/api/types'

// 예시 지도의 좌표 투영(동네·학교 지도 공통). 카카오맵 연동 시에는 SDK가 좌표를 처리하므로 이 파일은 필요 없어진다.
export const isUsable = (p: LatLng | null | undefined): p is LatLng => !!p && Number.isFinite(p.lat) && Number.isFinite(p.lng)

/** 모든 점의 경계를 기준으로 투영해, 선택이 바뀌어도 마커 위치가 움직이지 않는다. */
export function makeProjection(points: (LatLng | null | undefined)[]) {
  const usable = points.filter(isUsable)
  const lats = usable.map((p) => p.lat)
  const lngs = usable.map((p) => p.lng)
  const minLat = Math.min(...lats), minLng = Math.min(...lngs)
  const spanLat = Math.max(Math.max(...lats) - minLat, 0.01)
  const spanLng = Math.max(Math.max(...lngs) - minLng, 0.01)
  // 가장자리에 마커가 잘리거나 위쪽 안내 문구·아래쪽 범례와 겹치지 않도록 가로 12~88%, 세로 24~76% 안에 둔다.
  return (p: LatLng) => ({
    left: `${12 + ((p.lng - minLng) / spanLng) * 76}%`,
    top: `${76 - ((p.lat - minLat) / spanLat) * 52}%`,
  })
}
