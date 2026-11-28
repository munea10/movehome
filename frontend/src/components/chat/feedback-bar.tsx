import { ThumbsDown, ThumbsUp } from 'lucide-react'
import { useId, useSyncExternalStore } from 'react'
import { errorMessage } from '@/api/errors'
import { isFeedbackId } from '@/api/feedback'
import { canSubmitFeedback, getFeedbackEntries, submitFeedback, subscribeFeedback } from '@/lib/feedback-store'
import { cn } from '@/lib/cn'

/** 답변 평가(FR-019). 도움됨/도움 안 됨만 보내며 별점·댓글은 없다. 답변 ID가 요청에 쓸 수 없는 형식이면 보여 주지 않는다. */
export function FeedbackBar({ messageId }: { messageId: string }) {
  const entry = useSyncExternalStore(subscribeFeedback, getFeedbackEntries).get(messageId)
  const labelId = useId()
  if (!isFeedbackId(messageId)) return null

  const locked = !canSubmitFeedback(entry)
  const choices = [
    { helpful: true, label: '도움됨', Icon: ThumbsUp },
    { helpful: false, label: '도움 안 됨', Icon: ThumbsDown },
  ]

  let status = ''
  if (entry?.status === 'sending') status = '보내는 중…'
  else if (entry?.status === 'sent') {
    status = entry.isMock ? '의견이 접수됐어요. (개발용 예시라 실제로 저장되지는 않았어요.)' : '의견이 접수됐어요. 고마워요.'
  } else if (entry?.status === 'error' && entry.error?.code === 'ALREADY_SUBMITTED') {
    status = '이 답변에 대한 의견은 이미 접수돼 있어요(처음 보낸 의견만 저장해요).'
  } else if (entry?.status === 'error') {
    status = `${errorMessage(entry.error)} ${entry.error?.retryable ? '다시 눌러 보내 주세요.' : '의견을 접수하지 못했어요.'}`
  }

  return (
    <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-line pt-3">
      <span id={labelId} className="text-[13px] font-medium text-ink-muted">이 답변이 도움이 됐나요?</span>
      <div role="group" aria-labelledby={labelId} className="flex gap-2">
        {choices.map(({ helpful, label, Icon }) => {
          const selected = entry !== undefined && entry.helpful === helpful && entry.status !== 'error'
          return (
            <button
              key={label}
              type="button"
              aria-pressed={selected}
              disabled={locked}
              onClick={() => submitFeedback(messageId, helpful)}
              className={cn(
                'inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-[10px] border px-3 text-sm font-semibold transition-colors focus-visible:outline-brand disabled:cursor-default',
                selected ? 'border-brand bg-sky-100 text-brand' : 'border-line-strong bg-white text-ink hover:border-dusty hover:bg-sky-50 disabled:opacity-45',
              )}
            >
              <Icon aria-hidden className="size-4" /> {label}
            </button>
          )
        })}
      </div>
      <p role="status" className={cn('w-full text-[13px]', entry?.status === 'error' ? 'font-medium text-coral-ink' : 'text-ink-muted')}>{status}</p>
    </div>
  )
}
