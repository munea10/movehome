import { MapPinOff } from 'lucide-react'
import { Component, type ReactNode } from 'react'

/**
 * 예시 지도의 공통 틀(동네 추천·학교 지도가 함께 쓴다).
 * 카카오맵 연동 시 각 지도 컴포넌트(NeighborhoodMap·SchoolMap)가 이 틀 대신 SDK 지도를 쓰도록 바꾼다.
 * 외부 지도 없이 좌표를 평면에 투영하는 '예시 지도'이며 Mock 응답에서만 표시한다.
 */
/** 격자 배경, '실제 지도 아님' 표시, 범례를 가진 지도 틀. 마커는 children으로 넣는다. */
export function MapFrame({ label, legend, children }: { label: string; legend: ReactNode; children: ReactNode }) {
  return (
    <div className="relative h-[300px] overflow-hidden rounded-card border border-line bg-[#eef3f8] lg:h-[420px]" role="group" aria-label={label}>
      <div aria-hidden className="absolute inset-0 bg-[linear-gradient(#dde6ef_1px,transparent_1px),linear-gradient(90deg,#dde6ef_1px,transparent_1px)] bg-[size:36px_36px]" />
      <div aria-hidden className="absolute -bottom-24 -right-16 h-64 w-80 rounded-[50%] bg-sky/50" />
      {children}
      <p className="absolute left-3 top-3 max-w-[85%] rounded-lg bg-white/90 px-2.5 py-1.5 text-xs font-medium text-ink-muted backdrop-blur">
        예시 지도 (실제 지도 아님) · 카카오맵 연동 예정
      </p>
      <p aria-hidden className="absolute bottom-3 left-3 flex gap-3 rounded-lg bg-white/90 px-2.5 py-1.5 text-[11px] text-ink-muted backdrop-blur">
        {legend}
      </p>
    </div>
  )
}

/** 지도를 쓸 수 없을 때(미연동·로딩 실패) 목록은 그대로 보여 주고 지도 영역만 안내한다(UC E1). */
export function MapUnavailable({ reason, subject = '추천 동네가', listHint = '추천 목록과 주변 정보는' }: {
  reason: 'not-connected' | 'failed'
  /** 조사까지 포함한 주어. 예: '학교가' */
  subject?: string
  /** 조사까지 포함한 주어. 예: '학교 목록은' */
  listHint?: string
}) {
  return (
    <div role="status" className="flex min-h-[160px] flex-col items-start justify-center gap-2 rounded-card border border-dashed border-line-strong bg-white p-6">
      <MapPinOff aria-hidden className="size-6 text-dusty" />
      <p className="font-semibold">{reason === 'failed' ? '지도를 불러오지 못했어요.' : '지도는 아직 연결되지 않았어요.'}</p>
      <p className="text-sm text-ink-muted">
        {reason === 'failed' ? `${listHint} 그대로 볼 수 있어요.` : `카카오맵 연동 후 ${subject} 지도에 표시돼요. 지금은 목록으로 확인해 주세요.`}
      </p>
    </div>
  )
}

/** 지도 그리기 중 예외가 나도 목록 화면 전체가 무너지지 않게 한다. */
export class MapBoundary extends Component<{ children: ReactNode; subject?: string; listHint?: string }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? <MapUnavailable reason="failed" subject={this.props.subject} listHint={this.props.listHint} /> : this.props.children
  }
}
