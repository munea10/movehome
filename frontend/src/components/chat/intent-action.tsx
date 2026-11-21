import { ArrowRight, Info } from 'lucide-react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import type { ChatReply } from '@/lib/chat-store'

// 의도별 안내. 지원 혜택 외 화면은 아직 개발 전이므로 결과를 보여 주는 것처럼 표시하지 않고 이동만 안내한다.
const ACTIONS = {
  neighborhood: { text: '저장한 생활 조건으로 동네 3곳을 추천받을 수 있어요.', label: '동네 추천 보기', route: ROUTES.neighborhoods },
  benefit: { text: '구·군, 연령대, 가구 형태에 맞는 혜택을 따로 찾아볼 수 있어요.', label: '지원 혜택 보기', route: ROUTES.benefits },
  school: { text: '동네 주변 학교 정보는 학교 정보 화면에서 확인할 수 있어요.', label: '학교 정보 보기', route: ROUTES.schools },
} as const

export function IntentAction({ response }: { response: ChatReply }) {
  if (response.noEvidence) return null
  const { intent } = response
  if (intent !== 'neighborhood' && intent !== 'benefit' && intent !== 'school') return null
  const action = ACTIONS[intent]

  return (
    <div className="mt-4 rounded-xl border border-line bg-sky-50/70 p-4">
      <p className="text-sm leading-relaxed text-ink">{action.text}</p>
      {intent === 'school' && <p className="mt-1 text-xs text-ink-subtle">이 화면은 아직 개발 중이라 일부 기능만 보일 수 있어요.</p>}
      <Link to={action.route.path} className={buttonVariants({ variant: 'outline', size: 'sm', className: 'mt-3' })}>
        {action.label} <ArrowRight aria-hidden className="size-4" />
      </Link>
      {intent === 'benefit' && (
        <p className="mt-3 flex items-start gap-2 text-[13px] text-ink-muted">
          <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
          자격 충족 여부는 소관 기관에서 최종 확인해야 해요.
        </p>
      )}
    </div>
  )
}
