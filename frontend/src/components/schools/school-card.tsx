import { ExternalLink, MapPinOff } from 'lucide-react'
import type { SchoolItem } from '@/api/types'
import { safeHttpUrl } from '@/api/benefits'
import { cn } from '@/lib/cn'
import { formatDistance, SCHOOL_LEVEL_LABEL } from '@/lib/school-format'

const LEVEL_STYLE = { elementary: 'bg-sky-100 text-brand', middle: 'bg-lavender-100 text-lavender-ink', high: 'bg-coral-50 text-coral-ink' } as const

function Info({ label, value }: { label: string; value: string | null }) {
  return (
    <div className="rounded-xl bg-canvas px-2.5 py-2">
      <dt className="text-[11px] text-ink-subtle">{label}</dt>
      <dd className={cn('mt-0.5 break-words text-sm font-semibold', value ? 'text-ink' : 'text-ink-subtle')}>{value ?? '정보 없음'}</dd>
    </div>
  )
}

/** 학교 한 곳의 기본정보(FR-015). 순위나 배정 여부는 표시하지 않는다. 번호는 지도 마커와 같다. */
export function SchoolCard({ school, number, selected, onSelect }: { school: SchoolItem; number: number; selected: boolean; onSelect: () => void }) {
  const link = safeHttpUrl(school.website)
  const distance = formatDistance(school.distanceM)
  const hasLocation = !!school.center
  return (
    <li className={cn('rounded-card border bg-white transition-all', selected ? 'border-dusty shadow-soft ring-2 ring-sky-100' : 'border-line')}>
      <button type="button" onClick={onSelect} aria-pressed={selected} className="w-full rounded-card p-5 pb-3 text-left focus-visible:outline-brand">
        <span className="flex items-start gap-3">
          <span className={cn('grid size-8 shrink-0 place-items-center rounded-full text-sm font-bold', selected ? 'bg-brand text-white' : 'bg-sky-100 text-brand')}>{number}</span>
          <span className="min-w-0 flex-1">
            <span className="flex flex-wrap items-center gap-2">
              <span className="break-words text-lg font-bold">{school.name}</span>
              <span className={cn('rounded-lg px-2 py-0.5 text-xs font-semibold', LEVEL_STYLE[school.level])}>{SCHOOL_LEVEL_LABEL[school.level]}</span>
              {distance && <span className="text-sm text-ink-muted">검색한 곳에서 {distance}</span>}
            </span>
            <span className="mt-1 block break-words text-sm leading-relaxed text-ink-muted">{school.address}</span>
            <dl className="mt-3 grid grid-cols-2 gap-2">
              <Info label="설립 구분" value={school.establishmentType} />
              <Info label="남녀공학 여부" value={school.coeducation} />
            </dl>
            {!hasLocation && (
              <span className="mt-2 flex items-center gap-1.5 text-[13px] text-ink-subtle">
                <MapPinOff aria-hidden className="size-3.5" /> 위치 미확인 · 지도에는 표시되지 않아요
              </span>
            )}
          </span>
        </span>
      </button>
      <div className="border-t border-line px-5 py-3 text-sm">
        {link ? (
          <a href={link} target="_blank" rel="noopener noreferrer" aria-label={`${school.name} 홈페이지 (새 탭에서 열림)`} className="inline-flex max-w-full items-center gap-1.5 font-semibold text-brand underline underline-offset-2 focus-visible:outline-brand">
            <span className="min-w-0 break-all">홈페이지 {new URL(link).hostname}</span>
            <ExternalLink aria-hidden className="size-4 shrink-0" />
          </a>
        ) : (
          <span className="text-ink-subtle">홈페이지 정보 없음</span>
        )}
      </div>
    </li>
  )
}
