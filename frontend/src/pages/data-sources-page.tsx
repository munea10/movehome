import { ExternalLink, Info } from 'lucide-react'
import { safeHttpUrl } from '@/api/benefits'
import { useDataSources } from '@/api/data-sources'
import type { DataSource } from '@/api/types'
import { MockBadge } from '@/components/ui/mock-badge'
import { EmptyState, ErrorState } from '@/components/ui/state-views'
import { formatBaseDate } from '@/lib/benefit-format'

function SourceCard({ source, isMock }: { source: DataSource; isMock: boolean }) {
  const link = safeHttpUrl(source.url)
  const baseDate = formatBaseDate(source.baseDate)
  // 확인되지 않은 값은 만들지 않고 상태만 알린다.
  const pendingText = isMock ? '수집 전 · 연동 예정' : '확인된 정보 없음'
  const tone = source.status === 'collected' ? 'bg-sky-100 text-brand' : source.status === 'not_collected' ? 'border border-line text-ink-muted' : 'bg-coral-50 text-coral-ink'
  return (
    <li className="rounded-card border border-line bg-white p-5 shadow-soft md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="text-lg font-bold leading-snug">{source.name}</h3>
        {source.statusLabel && <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${tone}`}>{source.statusLabel}</span>}
      </div>
      <dl className="mt-4 space-y-3 text-sm leading-relaxed">
        <div>
          <dt className="font-semibold text-ink">제공 기관</dt>
          <dd className="mt-0.5 break-words text-ink-muted">{source.agency}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink">이용 조건</dt>
          <dd className="mt-0.5 break-words text-ink-muted">{source.usageTerms}</dd>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <dt className="font-semibold text-ink">갱신 주기</dt>
            <dd className="mt-0.5 text-ink-muted">{source.updateCycle ?? '미정'}</dd>
          </div>
          <div>
            <dt className="font-semibold text-ink">정보 기준일</dt>
            <dd className="mt-0.5 text-ink-muted">{baseDate ?? pendingText}</dd>
          </div>
        </div>
        {source.status !== undefined && (
          <div>
            <dt className="font-semibold text-ink">마지막 성공 수집일</dt>
            <dd className="mt-0.5 text-ink-muted">
              {source.lastCollectedAt ? source.lastCollectedAt.replaceAll('-', '.') : '아직 수집하지 않았어요'}
              {source.lastAttemptFailed && <span className="block text-coral-ink">최근 수집 시도가 실패해 이전 자료를 그대로 쓰고 있어요(기준일은 바꾸지 않았어요).</span>}
            </dd>
          </div>
        )}
        <div>
          <dt className="font-semibold text-ink">원문 링크</dt>
          <dd className="mt-0.5 text-ink-muted">
            {link ? (
              <a
                href={link}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={`${source.name} 원문 보기 (새 탭에서 열림)`}
                className="inline-flex max-w-full items-center gap-1.5 font-semibold text-brand underline underline-offset-2 focus-visible:outline-brand"
              >
                <span className="min-w-0 break-all">{new URL(link).hostname}</span>
                <ExternalLink aria-hidden className="size-4 shrink-0" />
              </a>
            ) : (
              pendingText
            )}
          </dd>
        </div>
      </dl>
    </li>
  )
}

/** 데이터 출처(FR-017): 서비스가 사용하는 데이터의 데이터명·제공 기관·이용 조건·기준일을 보여 준다. */
export function DataSourcesPage() {
  const query = useDataSources()
  const isMock = query.data?.isMock === true

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[1000px] px-5 py-8 md:px-8 md:py-12">
        <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">데이터 출처</h1>
        <p className="mt-3 text-[15px] leading-relaxed text-ink-muted">
          무브홈이 안내에 사용하는 데이터의 제공 기관, 이용 조건, 정보 기준일을 알려 드려요. 안내 정보는 각 기관의 기준일 기준이며 실제와 다를 수 있어요.
        </p>

        <section aria-labelledby="source-list" aria-busy={query.isFetching} className="mt-8">
          <div className="flex flex-wrap items-center gap-3">
            <h2 id="source-list" className="text-xl font-bold">사용하는 데이터</h2>
            {isMock && <MockBadge />}
          </div>
          {isMock && (
            <p className="mt-3 rounded-xl border border-taupe bg-sand px-4 py-3 text-sm leading-relaxed text-sand-ink">
              개발용 예시 화면이에요. 사용할 데이터 목록과 이용 조건은 기획 문서를 옮긴 것이고, 실제 수집은 시작 전이라 정보 기준일과 원문 링크는 아직 표시할 수 없어요.
            </p>
          )}
          <div aria-live="polite" className="mt-4">
            {query.isPending ? (
              <div role="status" aria-label="데이터 출처를 불러오는 중" className="grid gap-4 md:grid-cols-2">
                {[0, 1, 2, 3].map((i) => <div key={i} aria-hidden className="h-56 animate-pulse rounded-card bg-white" />)}
              </div>
            ) : query.isError ? (
              <ErrorState title="데이터 출처를 불러오지 못했어요." error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />
            ) : query.data.items.length === 0 ? (
              <EmptyState text="표시할 데이터 출처가 아직 없어요." />
            ) : (
              <>
                <p className="mb-3 text-sm text-ink-muted">데이터 {query.data.items.length}건</p>
                <ul className="grid gap-4 md:grid-cols-2">
                  {query.data.items.map((source) => <SourceCard key={source.id} source={source} isMock={isMock} />)}
                </ul>
              </>
            )}
          </div>
        </section>

        <section id="licenses" aria-labelledby="license-title" className="mt-10 scroll-mt-24">
          <h2 id="license-title" className="text-xl font-bold">오픈소스 라이선스</h2>
          <p className="mt-3 flex items-start gap-2 rounded-xl border border-line bg-white px-4 py-3 text-sm leading-relaxed text-ink-muted">
            <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
            사용하는 오픈소스의 출처와 이용 조건 안내는 준비 중이에요.
          </p>
        </section>
      </div>
    </div>
  )
}
