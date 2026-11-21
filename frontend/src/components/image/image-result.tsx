import { CalendarClock, ClipboardList, FileText, Info } from 'lucide-react'
import { MockBadge } from '@/components/ui/mock-badge'
import { ErrorState, NoEvidenceState } from '@/components/ui/state-views'
import { SourceList } from '@/components/chat/source-list'
import type { ImageReply } from '@/lib/image-store'
import type { Turn } from '@/lib/chat-store'

const NOT_FOUND = '안내문에서 확인하지 못했어요.'

function NoticeCard({ reply }: { reply: ImageReply }) {
  const notice = reply.notice
  if (!notice) return null
  return (
    <div className="mt-3 rounded-xl border border-line bg-canvas p-4">
      <h3 className="flex items-start gap-2 text-base font-bold leading-snug">
        <FileText aria-hidden className="mt-0.5 size-5 shrink-0 text-dusty" />
        <span className="min-w-0 break-words">{notice.title}</span>
      </h3>
      <dl className="mt-3 space-y-3 text-sm leading-relaxed">
        <div>
          <dt className="font-semibold">핵심 내용</dt>
          <dd className="mt-0.5 whitespace-pre-line break-words text-ink-muted">{notice.summary}</dd>
        </div>
        <div>
          <dt className="flex items-center gap-1 font-semibold"><CalendarClock aria-hidden className="size-4 text-dusty" /> 기한</dt>
          <dd className={notice.deadline ? 'mt-0.5 break-words text-ink' : 'mt-0.5 text-ink-subtle'}>{notice.deadline ?? NOT_FOUND}</dd>
        </div>
        <div>
          <dt className="flex items-center gap-1 font-semibold"><ClipboardList aria-hidden className="size-4 text-dusty" /> 준비물</dt>
          <dd className="mt-0.5">
            {notice.items.length === 0 ? (
              <span className="text-ink-subtle">{NOT_FOUND}</span>
            ) : (
              <ul className="list-disc space-y-0.5 pl-5 text-ink">
                {notice.items.map((item, i) => <li key={i} className="break-words">{item}</li>)}
              </ul>
            )}
          </dd>
        </div>
      </dl>
    </div>
  )
}

/** 사진 질문의 답변. 분석 결과가 없거나 인식하지 못한 경우를 오류와 구분해 안내한다. */
export function ImageAnswer({ turn, onRetry }: { turn: Turn; onRetry?: () => void }) {
  const reply = turn.imageReply
  return (
    <div className="flex items-start gap-3">
      <span aria-hidden className="mt-1 grid size-8 shrink-0 place-items-center rounded-full bg-gradient-to-br from-brand to-[#4b78a0] text-xs font-bold text-white">AI</span>
      <div className="min-w-0 flex-1 md:max-w-[85%]">
        {turn.status === 'pending' && (
          <div role="status" className="flex items-center gap-2 rounded-2xl rounded-tl-md border border-line bg-white px-4 py-3 text-sm text-ink-muted">
            <span aria-hidden className="size-2 animate-pulse rounded-full bg-dusty" />
            사진을 확인하고 있어요…
          </div>
        )}
        {turn.status === 'error' && <ErrorState error={turn.error} title="사진 분석 결과를 받지 못했어요." onRetry={onRetry} />}
        {turn.status === 'done' && reply && (
          <article className="rounded-2xl rounded-tl-md border border-line bg-white px-4 py-4 shadow-soft md:px-5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-semibold text-brand">
                {reply.imageType === 'notice' ? '안내문 요약' : reply.imageType === 'waste' ? '배출 안내' : '사진 확인'}
              </span>
              {reply.isMock && <MockBadge />}
            </div>
            {reply.isMock && (
              <p className="mt-3 rounded-lg border border-taupe bg-sand px-3 py-2 text-[13px] leading-relaxed text-sand-ink">
                실제 사진 분석 결과가 아니에요. 올린 사진을 읽지 않은 고정 예시이고, 사진은 이 브라우저 밖으로 전송되지 않았어요.
              </p>
            )}
            {reply.noEvidence ? (
              <div className="mt-3">
                <NoEvidenceState text="사진 속 내용을 알아보지 못했어요. 글자가 선명하게 보이도록 더 밝고 선명한 사진을 다시 올려 주세요." />
              </div>
            ) : (
              <>
                <p className="mt-3 whitespace-pre-line break-words text-[15px] leading-[1.75] text-ink">{reply.answer}</p>
                <NoticeCard reply={reply} />
                {reply.imageType === 'waste' && (
                  <p className="mt-3 flex items-start gap-2 text-[13px] text-ink-muted">
                    <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-dusty" />
                    물건 사진의 배출 안내 화면은 아직 개발 중이에요.
                  </p>
                )}
                <SourceList sources={reply.sources} isMock={reply.isMock} />
                {reply.imageType === 'notice' && (
                  <p className="mt-4 flex items-start gap-2 border-t border-line pt-3 text-[13px] leading-relaxed text-ink-muted">
                    <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
                    요약에 빠지거나 다른 내용이 있을 수 있어요. 기한과 신청 방법은 안내문 원문이나 담당 기관에서 꼭 확인해 주세요.
                  </p>
                )}
              </>
            )}
          </article>
        )}
      </div>
    </div>
  )
}
