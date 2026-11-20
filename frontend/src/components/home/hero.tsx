import { ArrowRight, FileText, Gift, House, MapPinned, School } from 'lucide-react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { AskBox } from './ask-box'

const QUICK_START = [
  { label: '살 동네를 고르고 있어요', to: ROUTES.conditions.path, icon: MapPinned },
  { label: '전입신고를 해야 해요', to: ROUTES.chat.path, icon: House },
  { label: '받을 수 있는 혜택이 궁금해요', to: ROUTES.benefits.path, icon: Gift },
  { label: '받은 안내문을 이해하고 싶어요', to: ROUTES.image.path, icon: FileText },
  { label: '아이 학교를 알아봐요', to: ROUTES.schools.path, icon: School },
]

export function Hero() {
  return (
    <section className="relative overflow-hidden">
      {/* 히어로에만 쓰는 은은한 그라데이션 포인트 */}
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10">
        <div className="absolute -left-40 -top-40 size-[560px] rounded-full bg-sky/45 blur-3xl" />
        <div className="absolute -right-32 top-10 size-[480px] rounded-full bg-lavender/30 blur-3xl" />
        <div className="absolute inset-x-0 bottom-0 h-32 bg-gradient-to-b from-transparent to-white" />
      </div>

      <div className="mx-auto grid max-w-[1200px] gap-10 px-5 pb-16 pt-12 md:px-8 md:pb-24 md:pt-20 lg:grid-cols-[minmax(0,1fr)_360px] lg:gap-14">
        <div className="animate-fade-up">
          <p className="inline-flex items-center gap-2 rounded-full border border-lavender-100 bg-white/70 px-3.5 py-1.5 text-[13px] font-semibold text-lavender-ink backdrop-blur">
            <span className="size-1.5 rounded-full bg-lavender" aria-hidden />
            부산 전입자를 위한 AI 정착 안내
          </p>
          <h1 className="mt-5 text-[34px] font-bold leading-[1.25] tracking-[-0.035em] text-ink sm:text-[44px] md:text-[54px]">
            부산에서의 새 출발,
            <br />
            <span className="bg-gradient-to-r from-brand to-[#6a6bd8] bg-clip-text text-transparent">물어보면 바로 알려드려요</span>
          </h1>
          <p className="mt-5 max-w-[560px] text-base leading-[1.75] text-ink-muted md:text-lg">
            전입 절차, 살기 좋은 동네, 받을 수 있는 혜택까지. 공공데이터를 근거로 답하고, 답변마다 출처를 함께 보여드려요.
          </p>
          <div className="mt-8 max-w-[680px]">
            <AskBox />
          </div>
        </div>

        <aside aria-labelledby="quick-start" className="animate-fade-up self-start rounded-card border border-line bg-white p-5 shadow-soft [animation-delay:120ms] md:p-6">
          <h2 id="quick-start" className="text-lg font-bold">
            어떤 상황인가요?
          </h2>
          <p className="mt-1 text-sm text-ink-muted">상황을 고르면 필요한 메뉴로 안내해요</p>
          <ul className="mt-4 divide-y divide-line">
            {QUICK_START.map(({ label, to, icon: Icon }) => (
              <li key={label}>
                <Link to={to} className="group flex min-h-14 items-center gap-3 py-2 text-[15px] font-medium text-ink">
                  <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-sky-50 text-brand transition-colors group-hover:bg-sky-100">
                    <Icon aria-hidden className="size-[18px]" />
                  </span>
                  <span className="flex-1">{label}</span>
                  <ArrowRight aria-hidden className="size-4 text-ink-subtle transition-transform group-hover:translate-x-0.5 group-hover:text-brand" />
                </Link>
              </li>
            ))}
          </ul>
        </aside>
      </div>
    </section>
  )
}
