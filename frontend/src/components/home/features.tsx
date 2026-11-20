import { ArrowUpRight, Camera, Gift, MapPinned, MessageCircle, School } from 'lucide-react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { SectionHeading } from './section-heading'

export function Features() {
  return (
    <section aria-labelledby="features" className="mx-auto max-w-[1200px] px-5 py-16 md:px-8 md:py-20">
      <SectionHeading id="features" eyebrow="무브홈 서비스" title="이사 전부터 정착 후까지" description="필요한 순간에 맞는 기능을 골라 쓰세요." />

      <div className="mt-8 grid gap-4 md:grid-cols-2 lg:grid-cols-4 lg:grid-rows-[auto_auto]">
        {/* 대표 기능: AI 상담 — 라벤더 포인트 */}
        <Link
          to={ROUTES.chat.path}
          className="group relative flex flex-col overflow-hidden rounded-card bg-gradient-to-br from-lavender-50 via-white to-sky-50 p-6 ring-1 ring-lavender-100 transition-shadow hover:shadow-lift md:col-span-2 md:p-8 lg:row-span-2"
        >
          <span className="grid size-12 place-items-center rounded-2xl bg-white text-lavender-ink shadow-soft">
            <MessageCircle aria-hidden className="size-6" />
          </span>
          <h3 className="mt-6 text-2xl font-bold tracking-[-0.02em]">AI 정착 상담</h3>
          <p className="mt-2 max-w-md leading-relaxed text-ink-muted">전입 절차와 생활 규칙을 공공 문서에서 찾아 답하고, 출처와 원문 링크를 함께 보여드려요.</p>

          <div aria-hidden className="mt-8 space-y-2.5 lg:mt-auto">
            <div className="ml-auto w-fit max-w-[85%] rounded-2xl rounded-br-md bg-brand px-4 py-2.5 text-sm text-white">
              확정일자는 어디서 받나요?
            </div>
            <div className="w-fit max-w-[92%] rounded-2xl rounded-bl-md border border-line bg-white px-4 py-3 text-sm leading-relaxed text-ink shadow-soft">
              <span className="mb-1 inline-block rounded-md bg-lavender-100 px-1.5 py-0.5 text-[11px] font-semibold text-lavender-ink">답변 예시</span>
              <br />
              주민센터 방문 또는 온라인으로 신청할 수 있어요.
              <span className="mt-2 block border-t border-dashed border-line pt-2 text-xs text-ink-subtle">출처: 문서명 · 원문 보기</span>
            </div>
          </div>
          <ArrowUpRight aria-hidden className="absolute right-6 top-6 size-5 text-ink-subtle transition-colors group-hover:text-brand" />
        </Link>

        <FeatureCard to={ROUTES.neighborhoods.path} icon={MapPinned} title="맞춤 동네 추천" text="직장·예산·선호 시설로 동네 3곳을 골라 지도에서 비교해요." className="md:col-span-2" accent="sky" />
        <FeatureCard to={ROUTES.benefits.path} icon={Gift} title="지원 혜택" text="구·군·연령대·가구 형태별 부산 혜택" accent="coral" />
        <FeatureCard to={ROUTES.image.path} icon={Camera} title="사진으로 질문" text="안내문 요약, 버릴 물건 배출 방법" accent="sky" />
        <FeatureCard to={ROUTES.schools.path} icon={School} title="학교 정보" text="동네 반경 2km 초·중·고 위치" className="md:col-span-2 lg:col-span-4 lg:flex-row lg:items-center" accent="plain" compact />
      </div>
    </section>
  )
}

type FeatureCardProps = {
  to: string
  icon: typeof Gift
  title: string
  text: string
  className?: string
  accent: 'sky' | 'coral' | 'plain'
  compact?: boolean
}

const ACCENT = {
  sky: 'bg-sky-50 text-brand',
  coral: 'bg-coral-50 text-coral-ink',
  plain: 'bg-canvas text-ink-muted',
}

function FeatureCard({ to, icon: Icon, title, text, className, accent, compact }: FeatureCardProps) {
  return (
    <Link
      to={to}
      className={`group relative flex flex-col gap-1 rounded-card border border-line bg-white p-6 transition-all hover:-translate-y-0.5 hover:border-dusty hover:shadow-soft ${className ?? ''}`}
    >
      <span className={`grid size-11 shrink-0 place-items-center rounded-xl ${ACCENT[accent]}`}>
        <Icon aria-hidden className="size-[22px]" />
      </span>
      <span className={compact ? 'lg:ml-4' : 'mt-4'}>
        <h3 className="text-lg font-bold">{title}</h3>
        <p className="mt-1 text-sm leading-relaxed text-ink-muted">{text}</p>
      </span>
      <ArrowUpRight aria-hidden className="absolute right-5 top-5 size-5 text-ink-subtle transition-colors group-hover:text-brand" />
    </Link>
  )
}
