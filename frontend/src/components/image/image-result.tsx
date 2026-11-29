import { CalendarClock, ClipboardList, Clock, FileText, Info, MapPin, Trash2 } from 'lucide-react'
import { useId, useState, type ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { ErrorState, NoEvidenceState } from '@/components/ui/state-views'
import { FeedbackBar } from '@/components/chat/feedback-bar'
import { SourceList } from '@/components/chat/source-list'
import type { ImageReply } from '@/lib/image-store'
import type { Turn } from '@/lib/chat-store'
import { DISTRICTS } from '@/lib/conditions'

const NOT_FOUND = '안내문에서 확인하지 못했어요.'
const WASTE_NOT_FOUND = '확인된 정보가 없어요.'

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

const WASTE_STATUS = {
  confirmed: { label: '원문 기준 안내', tone: 'bg-sky-100 text-brand' },
  needs_check: { label: '확인 필요', tone: 'bg-coral-50 text-coral-ink' },
  unavailable: { label: '자료 없음', tone: 'border border-line bg-white text-ink-muted' },
  unclassifiable: { label: '분류 불가', tone: 'bg-coral-50 text-coral-ink' },
} as const

function Row({ label, value, icon }: { label: string; value: string | null | undefined; icon?: ReactNode }) {
  return (
    <div>
      <dt className="flex items-center gap-1 font-semibold">{icon}{label}</dt>
      <dd className={value ? 'mt-0.5 whitespace-pre-line break-words text-ink' : 'mt-0.5 text-ink-subtle'}>{value || WASTE_NOT_FOUND}</dd>
    </div>
  )
}

function WasteCard({ reply }: { reply: ImageReply }) {
  const waste = reply.waste
  if (!waste) return null
  const status = waste.status
  const days = waste.days.length ? waste.days.join(', ') : null
  return (
    <div className="mt-3 rounded-xl border border-line bg-canvas p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="flex min-w-0 items-start gap-2 text-base font-bold leading-snug">
          <Trash2 aria-hidden className="mt-0.5 size-5 shrink-0 text-dusty" />
          <span className="min-w-0 break-words">{waste.itemName}</span>
        </h3>
        {status && <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${WASTE_STATUS[status].tone}`}>{WASTE_STATUS[status].label}</span>}
      </div>
      <dl className="mt-3 space-y-3 text-sm leading-relaxed">
        {waste.categoryLabel && <Row label="물품 분류" value={waste.categoryLabel} />}
        <Row label="안내 기준 구·군" value={waste.district} icon={<MapPin aria-hidden className="size-4 text-dusty" />} />
        {(!status || status === 'confirmed') && (
          <>
            <Row label="배출 방법" value={waste.method} />
            <Row label="배출 요일" value={days} icon={<CalendarClock aria-hidden className="size-4 text-dusty" />} />
            <Row label="배출 시간" value={waste.time} icon={<Clock aria-hidden className="size-4 text-dusty" />} />
            {status && <Row label="배출 장소" value={waste.place} />}
            {status && <Row label="예외 조건(미수거일 등)" value={waste.exceptions} />}
            {status && <Row label="원천 기준일" value={waste.baseDate} />}
          </>
        )}
      </dl>
      {status === 'unclassifiable' && (
        <p className="mt-3 text-sm leading-relaxed text-ink">{waste.reason ?? '사진만으로 배출 종류를 정할 수 없어요.'} 일반 생활쓰레기로 내놓지 말고 구·군 안내에서 배출 방법을 확인해 주세요.</p>
      )}
      {status === 'unavailable' && (
        <p className="mt-3 text-sm leading-relaxed text-ink-muted">이 구·군의 배출 규칙 자료를 확인하지 못했어요. 구·군청 안내에서 확인해 주세요.</p>
      )}
      {status === 'needs_check' && (
        <div className="mt-3">
          <p className="text-sm leading-relaxed text-ink">사는 곳에 맞는 규칙을 하나로 정할 수 없어 관리구역별 원문 조건을 보여 드려요. 내 주소가 어느 구역인지 확인한 뒤 따라 주세요.</p>
          <ul className="mt-2 space-y-2">
            {(waste.zones ?? []).map((zone, i) => (
              <li key={i} className="rounded-lg border border-line bg-white p-3 text-[13px] leading-relaxed">
                <p className="font-semibold break-words">{zone.managementArea ?? '관리구역 확인 불가'}</p>
                {zone.targetArea && <p className="break-words text-ink-muted">대상 지역: {zone.targetArea}</p>}
                <p className="break-words">배출 방법: {zone.method ?? WASTE_NOT_FOUND}</p>
                <p className="break-words">배출 요일(원문): {zone.daysRaw ?? WASTE_NOT_FOUND}</p>
                <p className="break-words">배출 시간: {zone.time ?? zone.timeRaw ?? WASTE_NOT_FOUND}</p>
                {zone.place && <p className="break-words">배출 장소: {zone.place}</p>}
                {zone.uncollectedDays && <p className="break-words">미수거일: {zone.uncollectedDays}</p>}
                {zone.baseDate && <p className="text-ink-subtle">원천 기준일 {zone.baseDate}</p>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

/** 구·군 정보 없이 요청한 배출 물품 사진: 구·군을 고르면 같은 사진으로 다시 안내한다(UC-004 E3). */
function DistrictPrompt({ onChoose }: { onChoose?: (district: string) => void }) {
  const id = useId()
  const [district, setDistrict] = useState('')
  return (
    <div className="mt-3 rounded-xl border border-line bg-canvas p-4">
      <label htmlFor={id} className="text-sm font-semibold">어느 구·군의 배출 방법을 알려 드릴까요?</label>
      {onChoose ? (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <select id={id} value={district} onChange={(e) => setDistrict(e.target.value)} className="h-11 min-w-0 flex-1 rounded-control border border-line-strong bg-white px-3 text-base text-ink focus-visible:outline-brand">
            <option value="">구·군을 선택해 주세요</option>
            {DISTRICTS.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <Button disabled={district === ''} onClick={() => onChoose(district)}>이 구·군으로 안내받기</Button>
        </div>
      ) : (
        <p className="mt-1 text-[13px] text-ink-subtle">사진이 지워졌거나 다른 질문이 이어져서 이 사진으로는 더 안내할 수 없어요. 사진을 다시 올리고 구·군을 선택해 주세요.</p>
      )}
    </div>
  )
}

/** 사진 질문의 답변. 분석 결과가 없거나 인식하지 못한 경우를 오류와 구분해 안내한다. */
export function ImageAnswer({ turn, onRetry, onChooseDistrict }: { turn: Turn; onRetry?: () => void; onChooseDistrict?: (district: string) => void }) {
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
              {reply.analysisMode === 'local' && (
                <span className="rounded-full bg-lavender-50 px-2.5 py-0.5 text-xs text-ink-muted">로컬 글자 인식 · 사진 외부 전송 없음</span>
              )}
            </div>
            {reply.isMock && (
              <p className="mt-3 rounded-lg border border-taupe bg-sand px-3 py-2 text-[13px] leading-relaxed text-sand-ink">
                실제 사진 분석 결과가 아니에요. 올린 사진을 읽지 않은 고정 예시이고, 사진은 이 브라우저 밖으로 전송되지 않았어요.
              </p>
            )}
            {reply.noEvidence ? (
              <div className="mt-3">
                <NoEvidenceState
                  text={reply.analysisMode === 'local'
                    ? '이 환경에서는 사진 속 글자만 읽을 수 있고 물품 모양은 알아보지 못해요. 안내문은 글자가 선명하게 보이도록 다시 찍어 주시고, 버릴 물품은 질문에 물품 이름(예: 소파, 건전지)을 함께 적어 주세요.'
                    : '사진 속 내용을 알아보지 못했어요. 글자가 선명하게 보이도록 더 밝고 선명한 사진을 다시 올려 주세요.'}
                />
              </div>
            ) : (
              <>
                <p className="mt-3 whitespace-pre-line break-words text-[15px] leading-[1.75] text-ink">{reply.answer}</p>
                <NoticeCard reply={reply} />
                {reply.needsDistrict && <DistrictPrompt onChoose={onChooseDistrict} />}
                <WasteCard reply={reply} />
                <SourceList sources={reply.sources} isMock={reply.isMock} />
                {reply.waste && (
                  <p className="mt-4 flex items-start gap-2 border-t border-line pt-3 text-[13px] leading-relaxed text-ink-muted">
                    <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
                    물품 종류와 배출 방법은 달라질 수 있어요. 배출 전에 해당 구·군의 최신 안내를 꼭 확인해 주세요.
                  </p>
                )}
                {reply.analysisMode === 'local' && reply.imageType === 'waste' && (
                  <p className="mt-3 text-[13px] leading-relaxed text-ink-muted">사진 속 물품을 인식한 것이 아니라 질문에 적은 물품 이름으로 배출 종류를 정했어요.</p>
                )}
                {reply.imageType === 'notice' && (
                  <p className="mt-4 flex items-start gap-2 border-t border-line pt-3 text-[13px] leading-relaxed text-ink-muted">
                    <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-coral-ink" />
                    요약에 빠지거나 다른 내용이 있을 수 있어요. 기한과 신청 방법은 안내문 원문이나 담당 기관에서 꼭 확인해 주세요.
                  </p>
                )}
                {/* 구·군을 고르기 전의 되묻기는 최종 답변이 아니므로 평가를 받지 않는다. */}
                {!reply.needsDistrict && <FeedbackBar messageId={reply.messageId} />}
              </>
            )}
          </article>
        )}
      </div>
    </div>
  )
}
