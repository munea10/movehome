import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { LatLng } from '@/api/types'
import { MapUnavailable } from '@/components/map/map-frame'
import { KakaoSdkError, loadKakaoMapSdk } from '@/lib/kakao-map-sdk'

/**
 * 카카오맵 번호 마커 지도(FR-008·016, 실제 모드). 기존 SDK 로더(kakao-map-sdk.ts)로 JavaScript 키만 써서 불러온다.
 * - 키가 없으면 '연결되지 않음', 불러오기 실패면 '불러오지 못함' 안내(MapUnavailable)로 바뀌고 목록은 그대로 쓴다(NFR-002).
 * - 마커는 키보드로 누를 수 있는 버튼이며 목록 번호와 같은 번호를 쓴다. 좌표를 모르는 항목은 지도에 그리지 않는다.
 * - 카카오 결과는 카카오맵 위에만 표시한다.
 */
export type MapMarker = {
  id: string
  position: LatLng
  /** 마커 안 글자(번호 등). 짧게 */
  label: string
  /** 화면 낭독기용 설명 */
  title: string
  kind: 'primary' | 'station' | 'facility' | 'origin'
}

type KakaoLatLng = unknown
type KakaoMap = { setBounds: (b: unknown) => void; setCenter: (p: KakaoLatLng) => void; setLevel: (n: number) => void; relayout: () => void }
type KakaoOverlay = { setMap: (m: KakaoMap | null) => void }
type KakaoApi = {
  LatLng: new (lat: number, lng: number) => KakaoLatLng
  Map: new (el: HTMLElement, opts: { center: KakaoLatLng; level: number }) => KakaoMap
  CustomOverlay: new (opts: { position: KakaoLatLng; content: HTMLElement; yAnchor?: number; clickable?: boolean; zIndex?: number }) => KakaoOverlay
  LatLngBounds: new () => { extend: (p: KakaoLatLng) => void }
}

const STYLE: Record<MapMarker['kind'], string> = {
  primary: 'grid size-9 place-items-center rounded-full border-[3px] border-white bg-white text-sm font-bold text-brand shadow-lift',
  station: 'grid size-7 place-items-center rounded-lg border-2 border-white bg-ink text-[11px] font-bold text-white shadow-soft',
  facility: 'grid size-6 place-items-center rounded-full border-2 border-white bg-coral-50 text-[10px] font-bold text-coral-ink shadow-soft',
  origin: 'grid size-7 place-items-center rounded-lg border-2 border-white bg-coral-50 text-[11px] font-bold text-coral-ink shadow-soft',
}
const ACTIVE = 'grid size-11 place-items-center rounded-full border-[3px] border-white bg-brand text-base font-bold text-white shadow-lift'

export function KakaoMarkerMap({ label, markers, selectedId, onSelect, subject, listHint }: {
  label: string
  markers: MapMarker[]
  selectedId?: string
  onSelect?: (id: string) => void
  subject?: string
  listHint?: string
}) {
  const box = useRef<HTMLDivElement>(null)
  const map = useRef<{ api: KakaoApi; map: KakaoMap } | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'not-connected' | 'failed'>('loading')
  // 화면이 렌더링마다 새 배열을 넘겨도 내용이 같으면 마커를 다시 그리지 않는다.
  const markerKey = JSON.stringify(markers)
  const latest = useRef({ markers, onSelect })
  useLayoutEffect(() => { latest.current = { markers, onSelect } })  // 그리기 효과(useEffect)보다 먼저 실행된다.

  useEffect(() => {
    let alive = true
    loadKakaoMapSdk()
      .then((maps) => {
        if (!alive || !box.current) return
        const api = maps as unknown as KakaoApi
        map.current = { api, map: new api.Map(box.current, { center: new api.LatLng(35.1796, 129.0756), level: 6 }) }
        setState('ready')
      })
      .catch((error: unknown) => {
        if (alive) setState(error instanceof KakaoSdkError && error.reason === 'not-configured' ? 'not-connected' : 'failed')
      })
    return () => { alive = false }
  }, [])

  useEffect(() => {
    const current = map.current
    if (state !== 'ready' || !current) return
    const { api, map: kmap } = current
    const { markers, onSelect } = latest.current
    const bounds = new api.LatLngBounds()
    const overlays = markers.map((marker) => {
      const active = marker.id === selectedId
      const element = document.createElement(onSelect && (marker.kind === 'primary') ? 'button' : 'span')
      element.className = active && marker.kind === 'primary' ? ACTIVE : STYLE[marker.kind]
      element.textContent = marker.label
      element.setAttribute('aria-label', marker.title)
      element.setAttribute('title', marker.title)
      if (element instanceof HTMLButtonElement) {
        element.type = 'button'
        element.setAttribute('aria-pressed', String(active))
        element.addEventListener('click', () => onSelect?.(marker.id))
      }
      const position = new api.LatLng(marker.position.lat, marker.position.lng)
      bounds.extend(position)
      const overlay = new api.CustomOverlay({ position, content: element, yAnchor: 0.5, clickable: true, zIndex: active ? 10 : marker.kind === 'primary' ? 5 : 3 })
      overlay.setMap(kmap)
      return overlay
    })
    if (markers.length === 1) {
      kmap.setCenter(new api.LatLng(markers[0].position.lat, markers[0].position.lng))
      kmap.setLevel(4)
    } else if (markers.length > 1) {
      kmap.setBounds(bounds)
    }
    return () => overlays.forEach((o) => o.setMap(null))
  }, [state, markerKey, selectedId])

  if (state === 'not-connected' || state === 'failed') {
    return <MapUnavailable reason={state === 'failed' ? 'failed' : 'not-connected'} subject={subject} listHint={listHint} />
  }
  return (
    <div className="relative h-[300px] overflow-hidden rounded-card border border-line bg-[#eef3f8] lg:h-[420px]" role="group" aria-label={label}>
      <div ref={box} className="absolute inset-0" />
      {state === 'loading' && <p role="status" className="absolute left-3 top-3 rounded-lg bg-white/90 px-2.5 py-1.5 text-xs text-ink-muted">지도를 불러오는 중이에요…</p>}
    </div>
  )
}
