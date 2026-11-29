import { MockBadge } from '@/components/ui/mock-badge'
import { ErrorState, NoEvidenceState } from '@/components/ui/state-views'
import { canChooseDistrict, isRetryableTurn, type ChatReply, type Turn } from '@/lib/chat-store'
import { INTENT_LABEL } from '@/lib/chat-intent'
import { ImageAnswer } from '@/components/image/image-result'
import { FeedbackBar } from './feedback-bar'
import { IntentAction } from './intent-action'
import { SourceList } from './source-list'

const NO_EVIDENCE_TEXT = {
  other: '무브홈은 부산 정착 정보(전입 절차, 동네, 혜택, 학교 등)에 대한 질문에 답해요. 부산 생활과 관련된 질문으로 바꿔 보세요.',
  // 실제 API에서 아직 연결하지 않은 기능이나 조건이 더 필요한 경우. 가짜 결과 대신 이유를 알린다.
  neighborhood: '동네 정보를 확인할 수 있는 자료를 찾지 못했어요. 동네 추천 화면에서 생활 조건으로 다시 찾아보세요.',
  school: '학교 정보를 확인할 수 있는 자료를 찾지 못했어요. 학교 정보 화면에서 동네나 역 이름으로 찾아보세요.',
  benefit: '혜택을 조회하려면 구·군, 연령대, 가구 형태가 모두 필요해요. 질문에 함께 적거나, 지원 혜택 화면에서 조건을 골라 조회해 주세요.',
  default: '확인 가능한 공공 자료를 찾지 못해 답변을 드리기 어려워요. 질문을 더 구체적으로 바꾸거나, 해당 기관에 직접 문의해 주세요.',
} as const

// 지역·조건이 서로 다르거나 여럿이라 서버가 임의로 고르지 않은 경우(H4)
const CLARIFY_TEXT = {
  district: '어느 구·군 기준인지 알려 주세요. 질문에 구·군 이름을 하나만 함께 적어 주시면 그 지역 자료로 찾아볼게요.',
  ageGroup: '연령이 대화와 저장한 생활 조건에서 서로 달라요. 질문에 나이를 함께 적어 주세요.',
  householdType: '가구 형태가 대화와 저장한 생활 조건에서 서로 달라요. 질문에 가구 형태(1인 가구, 부부 등)를 함께 적어 주세요.',
  conditions: '동네를 추천하려면 생활 조건(직장·학교 위치, 예산 등)이 필요해요. 생활 조건 화면에서 저장한 뒤 다시 물어봐 주세요. 특정 동네가 궁금하면 동 이름을 함께 적어 주세요.',
  location: '어느 곳 기준인지 알려 주세요. 역 이름(예: 서면역)이나 동 이름(예: 해운대구 우제1동)을 질문에 함께 적어 주세요.',
} as const

function noEvidenceText({ intent, isMock, clarify, noEvidenceReason }: ChatReply): string {
  if (clarify && clarify in CLARIFY_TEXT) return CLARIFY_TEXT[clarify]
  if (intent === 'other') return NO_EVIDENCE_TEXT.other
  // 조건은 갖췄지만 질문 주제에 맞는 혜택 원문 근거가 없음
  if (noEvidenceReason === 'no_source') return NO_EVIDENCE_TEXT.default
  if (isMock || intent === 'settlement') return NO_EVIDENCE_TEXT.default
  return NO_EVIDENCE_TEXT[intent]
}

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
              {response.classifier === 'rule' && (
                <span className="rounded-full bg-lavender-50 px-2.5 py-0.5 text-xs text-ink-muted">AI 없이 낱말 규칙으로 분류(내부 시연)</span>
              )}
            </div>
            {response.noEvidence ? (
              <div className="mt-3">
                <NoEvidenceState text={noEvidenceText(response)} />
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
