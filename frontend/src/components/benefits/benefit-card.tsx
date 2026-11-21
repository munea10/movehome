import { ArrowRight, CalendarClock, ClipboardList, Target } from 'lucide-react'
import { Link } from 'react-router-dom'
import { benefitDetailPath } from '@/app/routes'
import type { BenefitItem } from '@/api/types'
import { buttonVariants } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { formatBaseDate, LEVEL_LABEL } from '@/lib/benefit-format'
import { cn } from '@/lib/cn'

/** 혜택 목록 카드. 지원 대상 여부를 판단하지 않고 받은 정보를 비교하기 쉽게 보여 준다. */
export function BenefitCard({ item, isMock }: { item: BenefitItem; isMock: boolean }) {
  const baseDate = formatBaseDate(item.baseDate)
  return (
    <li className="flex min-w-0 flex-col break-words rounded-card border border-line bg-white p-5 shadow-soft md:p-6">
      <div className="flex flex-wrap items-center gap-2">
        <span
          className={cn(
            'rounded-lg px-2.5 py-1 text-xs font-semibold',
            item.level === 'city' ? 'bg-sky-100 text-brand' : 'bg-lavender-100 text-lavender-ink',
          )}
        >
          {item.agency}
        </span>
        <span className="text-xs text-ink-muted">{LEVEL_LABEL[item.level]}</span>
        {isMock && <MockBadge label="예시" className="ml-auto" />}
      </div>
      <h3 className="mt-3 text-lg font-bold leading-snug">{item.title}</h3>
      <dl className="mt-3 space-y-2 text-sm leading-relaxed">
        <div className="flex gap-2">
          <dt className="flex shrink-0 items-start gap-1 font-semibold text-ink"><Target aria-hidden className="mt-0.5 size-4 text-dusty" />지원 대상</dt>
          <dd className="min-w-0 text-ink-muted">{item.target}</dd>
        </div>
        <div className="flex gap-2">
          <dt className="flex shrink-0 items-start gap-1 font-semibold text-ink"><ClipboardList aria-hidden className="mt-0.5 size-4 text-dusty" />지원 내용</dt>
          <dd className="min-w-0 text-ink-muted">{item.summary}</dd>
        </div>
        <div className="flex gap-2">
          <dt className="flex shrink-0 items-start gap-1 font-semibold text-ink"><ClipboardList aria-hidden className="mt-0.5 size-4 text-dusty" />신청 방법</dt>
          <dd className="min-w-0 text-ink-muted">{item.applyMethod}</dd>
        </div>
      </dl>
      <div className="mt-4 flex flex-col gap-3 border-t border-line pt-4 sm:flex-row sm:items-center">
        <p className="flex items-center gap-1.5 text-[13px] text-ink-muted">
          <CalendarClock aria-hidden className="size-4 shrink-0" />
          {baseDate ? `정보 ${baseDate}` : '정보 기준일 미확인'}
        </p>
        <Link
          to={benefitDetailPath(item.id)}
          aria-label={`${item.title} 상세 정보 확인`}
          className={buttonVariants({ variant: 'outline', size: 'md', className: 'w-full sm:ml-auto sm:w-auto' })}
        >
          상세 정보 확인 <ArrowRight aria-hidden className="size-4" />
        </Link>
      </div>
    </li>
  )
}
