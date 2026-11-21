import { ArrowLeft, ExternalLink, Info, SearchX } from 'lucide-react'
import { useState, useSyncExternalStore, type ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import { isValidBenefitId, safeHttpUrl, useBenefitDetail } from '@/api/benefits'
import { ApiError } from '@/api/errors'
import type { BenefitDetailResponse } from '@/api/types'
import { ROUTES } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { ErrorState } from '@/components/ui/state-views'
import { FINAL_CHECK_NOTICE, formatBaseDate, LEVEL_LABEL } from '@/lib/benefit-format'
import { getBenefitState, subscribeBenefits } from '@/lib/benefits-store'
import { cn } from '@/lib/cn'

function BackLink() {
  return (
    <Link to={ROUTES.benefits.path} className={buttonVariants({ variant: 'ghost', size: 'sm', className: '-ml-3' })}>
      <ArrowLeft aria-hidden className="size-4" /> 혜택 목록으로
    </Link>
  )
}

function Row({ label, children, unknown }: { label: string; children: ReactNode; unknown?: boolean }) {
  return (
    <div className="grid gap-1 py-4 sm:grid-cols-[140px_1fr] sm:gap-6">
      <dt className="text-sm font-semibold text-ink">{label}</dt>
      <dd className={cn('min-w-0 whitespace-pre-line break-words text-[15px] leading-relaxed', unknown ? 'text-ink-muted' : 'text-ink')}>{children}</dd>
    </div>
  )
}

function NotFound() {
  return (
    <div className="flex flex-col items-start gap-3 rounded-card border border-dashed border-line-strong bg-white p-8">
      <SearchX aria-hidden className="size-7 text-dusty" />
      <h1 className="text-xl font-bold">찾을 수 없는 혜택이에요</h1>
      <p className="text-sm leading-relaxed text-ink-muted">주소가 잘못됐거나 더 이상 제공하지 않는 혜택일 수 있어요. 목록에서 다시 선택해 주세요.</p>
      <Link to={ROUTES.benefits.path} className={buttonVariants({ variant: 'primary', size: 'md' })}>지원 혜택 목록 보기</Link>
    </div>
  )
}

function Detail({ detail }: { detail: BenefitDetailResponse }) {
  const mock = detail.isMock === true
  const link = safeHttpUrl(detail.url)
  const baseDate = formatBaseDate(detail.baseDate)
  const unknownText = mock ? '연동 예정 (예시 데이터에는 포함되지 않아요)' : '확인된 정보가 없어요. 소관 기관에 문의해 주세요.'
  const extraNotice = detail.notice.trim() !== FINAL_CHECK_NOTICE ? detail.notice : null

  return (
    <article>
      <header className="rounded-card border border-line bg-white p-5 shadow-soft md:p-7">
        <div className="flex flex-wrap items-center gap-2">
          <span className={cn('rounded-lg px-2.5 py-1 text-xs font-semibold', detail.level === 'city' ? 'bg-sky-100 text-brand' : 'bg-lavender-100 text-lavender-ink')}>
            {detail.agency}
          </span>
          <span className="text-xs text-ink-muted">{LEVEL_LABEL[detail.level]}</span>
          {mock && <MockBadge />}
        </div>
        <h1 className="mt-3 text-2xl font-bold leading-snug tracking-[-0.02em] md:text-3xl">{detail.title}</h1>
        {mock && (
          <p className="mt-3 text-sm leading-relaxed text-sand-ink">개발용 예시 데이터예요. 실제 정책 내용이 아니에요.</p>
        )}
      </header>

      <p role="note" className="mt-4 flex items-start gap-2 rounded-xl border border-coral/40 bg-coral-50 px-4 py-3 text-sm font-medium leading-relaxed text-coral-ink">
        <Info aria-hidden className="mt-0.5 size-4 shrink-0" />
        <span>
          {FINAL_CHECK_NOTICE}
          {extraNotice && <span className="mt-1 block font-normal">{extraNotice}</span>}
        </span>
      </p>

      <dl className="mt-4 divide-y divide-line rounded-card border border-line bg-white px-5 shadow-soft md:px-7">
        <Row label="지원 대상">{detail.target}</Row>
        <Row label="지원 내용">{detail.content}</Row>
        <Row label="신청 방법">{detail.applyMethod}</Row>
        <Row label="신청 기간" unknown={!detail.applyPeriod}>{detail.applyPeriod || unknownText}</Row>
        <Row label="문의처" unknown={!detail.contact}>{detail.contact || unknownText}</Row>
        <Row label="소관 기관">{detail.agency}</Row>
        <Row label="정보 기준일" unknown={!baseDate}>{baseDate ?? unknownText}</Row>
        <Row label="공식 원문" unknown={!link}>
          {link ? (
            <a
              href={link}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex max-w-full items-center gap-1.5 font-semibold text-brand underline underline-offset-2 focus-visible:outline-brand"
            >
              <span className="min-w-0 break-all">{new URL(link).hostname} 에서 원문 보기</span>
              <ExternalLink aria-hidden className="size-4 shrink-0" />
              <span className="sr-only">(새 탭에서 열림)</span>
            </a>
          ) : (
            unknownText
          )}
        </Row>
      </dl>
    </article>
  )
}

/** 지원 혜택 상세(FR-011). 혜택 ID만으로 조회하므로 직접 접근·새로고침이 가능하다. */
export function BenefitDetailPage() {
  const { benefitId } = useParams()
  const validId = isValidBenefitId(benefitId)
  const { revision } = useSyncExternalStore(subscribeBenefits, getBenefitState)
  const [openedRevision] = useState(revision)
  const expired = openedRevision !== revision
  const query = useBenefitDetail(benefitId, !expired)
  const notFound = !validId || (query.error instanceof ApiError && query.error.status === 404)

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[820px] px-5 py-8 md:px-8 md:py-12">
        <BackLink />
        <div className="mt-3">
          {expired ? (
            <p role="status" className="rounded-xl border border-line bg-white p-5 text-ink-muted">
              이용 세션이 만료되어 혜택 상세를 지웠어요. 목록에서 다시 선택해 주세요.
            </p>
          ) : notFound ? (
            <NotFound />
          ) : query.isError ? (
            <ErrorState
              title="혜택 상세를 불러오지 못했어요."
              error={query.error}
              onRetry={query.error instanceof ApiError && query.error.retryable ? () => void query.refetch() : undefined}
              retrying={query.isFetching}
            />
          ) : query.data ? (
            <Detail detail={query.data} />
          ) : (
            <div role="status" aria-busy="true" aria-label="혜택 상세를 불러오는 중" className="h-[420px] animate-pulse rounded-card bg-white" />
          )}
        </div>
      </div>
    </div>
  )
}
