import { MockBadge } from '@/components/ui/mock-badge'
import { ErrorState, NoEvidenceState } from '@/components/ui/state-views'
import { canChooseDistrict, isRetryableTurn, type Turn } from '@/lib/chat-store'
import { INTENT_LABEL } from '@/lib/chat-intent'
import { ImageAnswer } from '@/components/image/image-result'
import { FeedbackBar } from './feedback-bar'
import { IntentAction } from './intent-action'
import { SourceList } from './source-list'

const NO_EVIDENCE_TEXT = {
  other: '무브홈은 부산 정착 정보(전입 절차, 동네, 혜택, 학교 등)에 대한 질문에 답해요. 부산 생활과 관련된 질문으로 바꿔 보세요.',
  default: '확인 가능한 공공 자료를 찾지 못해 답변을 드리기 어려워요. 질문을 더 구체적으로 바꾸거나, 해당 기관에 직접 문의해 주세요.',
} as const

export function MessageList({
  turns,
  onRetry,
  onChooseDistrict,
  busy,
}: {
  turns: readonly Turn[]
  onRetry: (id: number) => void
  onChooseDistrict: (id: number, district: string) => void
  busy: boolean
}) {
  const last = turns.at(-1)

  return (
    <div role="log" aria-label="상담 대화" aria-live="polite" className="flex flex-col gap-6">
      {turns.map((t) => (
        <div key={t.id} className="flex flex-col gap-3">
          <div className="flex justify-end">
            <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand px-4 py-3 text-[15px] leading-relaxed text-white md:max-w-[75%]">
              <span className="sr-only">내 질문: </span>
              {t.image ? `사진 1장 · ${t.query || '안내문 요약 요청'}` : t.query}
            </p>
          </div>
          {t.image ? (
            <ImageAnswer
              turn={t}
              onRetry={!busy && last?.id === t.id && isRetryableTurn(t) ? () => onRetry(t.id) : undefined}
              onChooseDistrict={!busy && canChooseDistrict(t) ? (district) => onChooseDistrict(t.id, district) : undefined}
            />
          ) : (
            <AssistantBlock
              turn={t}
              onRetry={!busy && last?.id === t.id && isRetryableTurn(t) ? () => onRetry(t.id) : undefined}
            />
          )}
        </div>
      ))}
    </div>
  )
}

function AssistantBlock({ turn, onRetry }: { turn: Turn; onRetry?: () => void }) {
  const { response } = turn

  return (
    <div className="flex items-start gap-3">
      <span aria-hidden className="mt-1 grid size-8 shrink-0 place-items-center rounded-full bg-gradient-to-br from-brand to-[#4b78a0] text-xs font-bold text-white">
        AI
      </span>
      <div className="min-w-0 flex-1 md:max-w-[85%]">
        {turn.status === 'pending' && (
          <div role="status" className="flex items-center gap-2 rounded-2xl rounded-tl-md border border-line bg-white px-4 py-3 text-sm text-ink-muted">
            <span aria-hidden className="size-2 animate-pulse rounded-full bg-dusty" />
            답변을 준비하고 있어요…
          </div>
        )}

        {turn.status === 'error' && (
          <ErrorState
            error={turn.error}
            title="답변을 받지 못했어요."
            onRetry={onRetry}
          />
        )}

        {turn.status === 'done' && response && (
          <article className="rounded-2xl rounded-tl-md border border-line bg-white px-4 py-4 shadow-soft md:px-5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-semibold text-brand">
                {INTENT_LABEL[response.intent]}
              </span>
              {response.isMock === true && <MockBadge />}
            </div>
            {response.noEvidence ? (
              <div className="mt-3">
                <NoEvidenceState text={response.intent === 'other' ? NO_EVIDENCE_TEXT.other : NO_EVIDENCE_TEXT.default} />
              </div>
            ) : (
              <>
                <p className="mt-3 whitespace-pre-line break-words text-[15px] leading-[1.75] text-ink">{response.answer}</p>
                <SourceList sources={response.sources} isMock={response.isMock === true} />
                <IntentAction response={response} />
                <FeedbackBar messageId={response.messageId} />
              </>
            )}
          </article>
        )}
      </div>
    </div>
  )
}
