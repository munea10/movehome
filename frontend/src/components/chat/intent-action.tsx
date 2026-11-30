import { ArrowRight, Info } from 'lucide-react'
import { Link } from 'react-router-dom'
import { benefitDetailPath, ROUTES } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import type { ChatReply } from '@/lib/chat-store'

// 의도별 안내. 상담 답변에 화면의 결과를 섞어 보여 주지 않고, 해당 화면으로 이동만 안내한다(주소 같은 입력은 화면에서 직접 한다).
const ACTIONS = {
  neighborhood: { text: '저장한 생활 조건으로 동네 3곳을 추천받을 수 있어요.', label: '동네 추천 보기', route: ROUTES.neighborhoods },
  benefit: { text: '구·군, 연령대, 가구 형태에 맞는 혜택을 따로 찾아볼 수 있어요.', label: '지원 혜택 보기', route: ROUTES.benefits },
  school: { text: '동네 주변 학교 정보는 학교 정보 화면에서 확인할 수 있어요.', label: '학교 정보 보기', route: ROUTES.schools },
} as const

// 전용 화면 안내 답변(guide)의 이동 버튼. 자동 이동하지 않고 사용자가 누를 때만 이동한다(대화·생활 조건은 그대로 남는다).
const GUIDES = {
  neighborhoods: { label: '동네 추천 바로가기', route: ROUTES.neighborhoods },
  benefits: { label: '지원 혜택 바로가기', route: ROUTES.benefits },
} as const

export function IntentAction({ response }: { response: ChatReply }) {
  if (response.noEvidence) return null
  const { intent } = response
  if (response.guide) {
    const guide = GUIDES[response.guide]
    return (
      <div className="mt-4 rounded-xl border border-line bg-sky-50/70 p-4">
        <Link to={guide.route.path} className={buttonVariants({ size: 'md' })}>
          {guide.label} <ArrowRight aria-hidden className="size-4" />
        </Link>
        {response.guide === 'benefits' && (
          <p className="mt-3 flex items-start gap-2 text-[13px] text-ink-muted">
            <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
            자격 충족 여부는 소관 기관에서 최종 확인해야 해요.
          </p>
        )}
      </div>
    )
  }
  if (intent !== 'neighborhood' && intent !== 'benefit' && intent !== 'school') return null
  const action = ACTIONS[intent]

  return (
    <div className="mt-4 rounded-xl border border-line bg-sky-50/70 p-4">
      {intent === 'benefit' && response.benefitLinks && response.benefitLinks.length > 0 && (
        <ul className="mb-3 space-y-1.5" aria-label="답변에 쓴 혜택의 상세 정보">
          {response.benefitLinks.map((link) => (
            <li key={link.id}>
              <Link to={benefitDetailPath(link.id)} className="inline-flex items-start gap-1 break-words text-sm font-semibold text-brand underline-offset-2 hover:underline focus-visible:outline-brand">
                <ArrowRight aria-hidden className="mt-0.5 size-4 shrink-0" /> {link.title} 상세·원문 보기
              </Link>
            </li>
          ))}
        </ul>
      )}
      <p className="text-sm leading-relaxed text-ink">{action.text}</p>
      {intent === 'school' && <p className="mt-1 text-xs text-ink-subtle">실제 배정 학교는 관할 교육지원청에서 확인해야 해요.</p>}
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
