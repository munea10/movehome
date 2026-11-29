import { ExternalLink } from 'lucide-react'
import type { Neighborhood, NeighborhoodCompareItem } from '@/api/types'
import { safeHttpUrl } from '@/api/benefits'
import { formatBaseDate } from '@/lib/benefit-format'
import { cn } from '@/lib/cn'
import { FACILITY_OPTIONS } from '@/lib/conditions'

const NO_DATA = '자료 없음'
const won = (v: number | null | undefined) => (v === null || v === undefined ? NO_DATA : `${v.toLocaleString('ko-KR')}만원`)
const facilityLabel = (code: string) => FACILITY_OPTIONS.find((o) => o.code === code)?.label ?? code

type Item = NeighborhoodCompareItem & Pick<Neighborhood, 'facilityCountsAtLeast'>
type Row = { label: string; cell: (n: Item) => string }
const samples = (v: number | undefined) => (v === undefined ? NO_DATA : v > 0 ? `${v.toLocaleString('ko-KR')}건` : NO_DATA)
const count = (n: Item, code: string) => `${n.facilityCounts?.[code] ?? 0}곳${n.facilityCountsAtLeast?.[code] ? ' 이상' : ''}`

/** 동네별 값을 그대로 보여 준다. 점수·순위는 계산하지 않는다. 값이 없으면 '자료 없음'. */
function buildRows(items: Item[]): Row[] {
  const codes: string[] = []
  for (const n of items) for (const code of Object.keys(n.facilityCounts ?? {})) if (!codes.includes(code)) codes.push(code)
  return [
    { label: '평균 월세', cell: (n) => won(n.rent?.avgMonthly) },
    { label: '평균 보증금(월세)', cell: (n) => won(n.rent?.avgDeposit) },
    // 실제 백엔드가 주는 경우에만 표시: 전세 평균·표본 수·기간(평균은 산술평균, 아파트 실거래 기준)
    ...(items.some((n) => n.rent && 'jeonseAvgDeposit' in n.rent) ? [
      { label: '월세 표본 수', cell: (n: Item) => samples(n.rent?.monthlySamples) },
      { label: '평균 전세금', cell: (n: Item) => won(n.rent?.jeonseAvgDeposit) },
      { label: '전세 표본 수', cell: (n: Item) => samples(n.rent?.jeonseSamples) },
      { label: '통계 기간', cell: (n: Item) => n.rent?.period ?? NO_DATA },
      { label: '통계 범위', cell: (n: Item) => (!n.rent ? NO_DATA : n.rent.complete === false ? '일부 거래만 반영' : '연결된 거래 전체') },
    ] : []),
    { label: '가까운 도시철도역', cell: (n) => (n.station ? `${n.station.name} (${n.station.line})` : NO_DATA) },
    { label: '역까지 직선거리', cell: (n) => (n.station ? `${n.station.distanceM.toLocaleString('ko-KR')}m` : NO_DATA) },
    {
      label: '선호 시설 검색 결과 (합계)',
      cell: (n) => (n.facilityCounts ? `${Object.values(n.facilityCounts).reduce((a, b) => a + b, 0)}곳${Object.values(n.facilityCountsAtLeast ?? {}).some(Boolean) ? ' 이상' : ''}` : NO_DATA),
    },
    // 시설 코드별 집계 중 이 동네에 없는 코드는 0곳으로 본다(계약 초안, 미합의). 검색 결과 수이며 실제 전체 시설 수가 아니다.
    ...codes.map((code) => ({ label: `└ ${facilityLabel(code)}`, cell: (n: Item) => (n.facilityCounts ? count(n, code) : NO_DATA) })),
  ]
}

/** 선택한 동네 2~3곳의 비교표(FR-009). 좁은 화면에서는 가로로 스크롤하고 항목 열은 고정한다. */
export function CompareTable({ items }: { items: Item[] }) {
  const rows = buildRows(items)
  return (
    <div className="overflow-x-auto rounded-card border border-line bg-white shadow-soft" tabIndex={0} role="region" aria-label="동네 비교표 (내용이 넘치면 좌우로 밀어 볼 수 있어요)">
      <table className="w-full border-collapse text-left text-[13px] md:text-sm">
        <caption className="sr-only">선택한 동네 {items.length}곳의 주거비, 도시철도역 거리, 선호 시설 수 비교</caption>
        <thead>
          <tr className="border-b border-line bg-sky-50/60">
            <th scope="col" className="sticky left-0 z-10 w-[78px] bg-sky-50 px-2 py-3 text-xs font-semibold text-ink-muted md:w-[170px] md:px-4 md:text-[13px]">항목</th>
            {items.map((n) => (
              <th key={n.id} scope="col" className="px-2 py-3 align-bottom md:px-4">
                <span className="block text-[15px] font-bold md:text-base">{n.name}</span>
                <span className="block text-xs font-medium text-ink-subtle">{n.district}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label} className="border-b border-line last:border-b-0">
              <th scope="row" className="sticky left-0 z-10 bg-white px-2 py-3 text-xs font-semibold text-ink md:px-4 md:text-[13px]">{row.label}</th>
              {items.map((n) => {
                const value = row.cell(n)
                return <td key={n.id} className={cn('px-2 py-3 font-semibold md:px-4', value === NO_DATA ? 'font-normal text-ink-subtle' : 'text-ink')}>{value}</td>
              })}
            </tr>
          ))}
          <tr>
            <th scope="row" className="sticky left-0 z-10 bg-white px-2 py-3 align-top text-xs font-semibold text-ink md:px-4 md:text-[13px]">출처</th>
            {items.map((n) => (
              <td key={n.id} className="px-2 py-3 align-top text-xs font-normal leading-relaxed text-ink-muted md:px-4">
                {n.sources.length === 0 && NO_DATA}
                <ul className="space-y-1">
                  {n.sources.map((s, i) => {
                    const link = safeHttpUrl(s.url)
                    const date = formatBaseDate(s.baseDate)
                    return (
                      <li key={i} className="break-words">
                        {link ? (
                          <a href={link} target="_blank" rel="noopener noreferrer" aria-label={`${s.title} 원문 (새 탭에서 열림)`} className="inline-flex items-center gap-0.5 font-medium text-brand underline underline-offset-2">
                            {s.title}<ExternalLink aria-hidden className="size-3" />
                          </a>
                        ) : (
                          s.title
                        )}
                        <span className="block text-ink-subtle">{date ?? '기준일 미확인'}</span>
                      </li>
                    )
                  })}
                </ul>
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  )
}
