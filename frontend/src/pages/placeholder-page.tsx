import { ArrowLeft, Construction } from 'lucide-react'
import { useEffect, useSyncExternalStore } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ROUTES, type RouteInfo } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import { claimPendingAsk, getPendingAsk, subscribePendingAsk } from '@/lib/pending-ask'

/** 다음 단계에서 상세 구현할 화면의 기본 틀 */
export function PlaceholderPage({ route }: { route: RouteInfo }) {
  const location = useLocation()
  const isImage = route.path === ROUTES.image.path
  const pending = useSyncExternalStore(subscribePendingAsk, () => isImage ? getPendingAsk(location.key) : null)
  useEffect(() => {
    if (isImage) claimPendingAsk(location.key)
  }, [isImage, location.key])

  return (
    <div className="mx-auto max-w-[1200px] px-5 py-12 md:px-8 md:py-16">
      <p className="text-sm font-semibold text-brand">{route.uiId}</p>
      <h1 className="mt-2 text-3xl font-bold tracking-[-0.02em] md:text-4xl">{route.title}</h1>
      <p className="mt-3 max-w-2xl text-base leading-relaxed text-ink-muted">{route.description}</p>

      {pending && (
        <div className="mt-8 rounded-card border border-lavender-100 bg-lavender-50 p-5">
          <p className="text-sm font-semibold text-lavender-ink">홈에서 전달된 질문</p>
          {pending.question && <p className="mt-2 text-ink">{pending.question}</p>}
          {pending.imageName && <p className="mt-1 text-sm text-ink-muted">첨부 사진: {pending.imageName}</p>}
        </div>
      )}

      <div className="mt-8 flex flex-col items-start gap-4 rounded-card border border-dashed border-line-strong bg-canvas p-6 md:p-8">
        <Construction aria-hidden className="size-8 text-dusty" />
        <div>
          <p className="font-semibold">다음 개발 단계에서 구현할 화면이에요.</p>
          <p className="mt-1 text-sm text-ink-muted">관련 요구사항: {route.requirements.join(', ')}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link to="/" className={buttonVariants({ variant: 'outline', size: 'sm' })}>
            <ArrowLeft aria-hidden className="size-4" />
            홈으로
          </Link>
          {/* 동네 추천·혜택은 생활 조건을 먼저 입력해야 하므로 입력 화면으로 연결한다. */}
          {(route.path === ROUTES.neighborhoods.path || route.path === ROUTES.benefits.path) && (
            <Link to={ROUTES.conditions.path} className={buttonVariants({ variant: 'primary', size: 'sm' })}>
              생활 조건 입력하기
            </Link>
          )}
        </div>
      </div>
    </div>
  )
}
