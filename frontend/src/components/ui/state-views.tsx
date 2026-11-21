import { AlertCircle, Info, RotateCw } from 'lucide-react'
import { errorMessage } from '@/api/errors'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/cn'

// 로딩·오류·빈 결과·근거 없음 상태의 공통 표시. 새 화면은 이 컴포넌트를 재사용한다.

export function LoadingState({ label = '불러오는 중', className }: { label?: string; className?: string }) {
  return <div aria-busy="true" aria-label={label} className={cn('h-[200px] animate-pulse rounded-card bg-white', className)} />
}

/** error가 ApiError면 코드별 안내 문구를 보여 준다. 재시도는 사용자가 직접 누른다. */
export function ErrorState({
  error,
  onRetry,
  retrying,
  title = '정보를 불러오지 못했어요.',
}: {
  title?: string
  error?: unknown
  onRetry?: () => void
  retrying?: boolean
}) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-card border border-coral/40 bg-coral-50 p-6">
      <AlertCircle aria-hidden className="size-6 text-coral-ink" />
      <p className="font-semibold">{title}</p>
      <p className="text-sm text-ink-muted">
        {error ? errorMessage(error) : '잠시 후 다시 시도해 주세요.'} 다른 기능은 계속 이용할 수 있어요.
      </p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying}>
          <RotateCw aria-hidden className={cn('size-4', retrying && 'animate-spin')} /> 다시 시도
        </Button>
      )}
    </div>
  )
}

export function EmptyState({ text }: { text: string }) {
  return <p className="rounded-card border border-dashed border-line-strong bg-white p-8 text-center text-ink-muted">{text}</p>
}

/** 근거 부족으로 답변을 생성하지 않은 경우(AI-REQ-01). 오류가 아니므로 재시도 버튼을 두지 않는다. */
export function NoEvidenceState({ text = '관련 근거 자료를 찾지 못해 답변을 드리기 어려워요. 질문을 조금 더 구체적으로 바꿔 보세요.' }: { text?: string }) {
  return (
    <div role="status" className="flex items-start gap-3 rounded-card border border-lavender-100 bg-lavender-50 p-5">
      <Info aria-hidden className="mt-0.5 size-5 shrink-0 text-lavender-ink" />
      <p className="text-sm leading-relaxed text-ink">{text}</p>
    </div>
  )
}
