import { Sparkles } from 'lucide-react'
import type { ChatNotice } from '@/lib/chat-store'

const SUGGESTIONS = [
  '전입신고는 언제까지 해야 하나요?',
  '확정일자는 어디서 받나요?',
  '대형폐기물은 어떻게 버려요?',
  '청년이 받을 수 있는 혜택이 있나요?',
  '출퇴근하기 좋은 동네를 추천해 주세요',
  '아이 학교는 어떻게 알아보나요?',
]

const NOTICE_TEXT = {
  idle: '30분 동안 사용하지 않아 이전 대화를 지웠어요.',
  'session-expired': '세션이 만료되어 이전 대화를 지웠어요. 새로 질문해 주세요.',
} as const

export function Welcome({ onPick, notice }: { onPick: (q: string) => void; notice: ChatNotice }) {
  return (
    <div className="flex flex-col items-center py-4 text-center md:py-10">
      {notice && (
        <p role="status" className="mb-6 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">
          {NOTICE_TEXT[notice]}
        </p>
      )}
      <span aria-hidden className="grid size-11 place-items-center rounded-2xl bg-gradient-to-br from-brand to-[#4b78a0] text-white shadow-lift md:size-14">
        <Sparkles className="size-6 md:size-7" />
      </span>
      <h2 className="mt-3 text-xl font-bold tracking-[-0.02em] md:mt-5 md:text-3xl">무엇이 궁금하세요?</h2>
      <p className="mt-2 max-w-md text-sm leading-relaxed text-ink-muted md:text-[15px]">
        전입 절차와 생활 규칙, 동네, 혜택, 학교까지 부산 정착에 관한 질문을 해 보세요. 답변에는 근거 자료를 함께 보여드려요.
      </p>
      <p className="mt-2 max-w-md text-[13px] leading-relaxed text-ink-muted">
        받은 안내문·고지서 사진을 입력창의 사진 버튼으로 올리면 제목, 핵심 내용, 기한, 준비물을 정리해 드려요.
      </p>
      <p className="mt-2 max-w-md text-[13px] leading-relaxed text-ink-muted">
        30분 동안 사용하지 않으면 이 화면의 대화가 지워져요. 답변의 최종 확인은 해당 기관에서 해 주세요.
      </p>
      <ul className="mt-4 grid w-full max-w-[640px] grid-cols-2 gap-2 md:mt-6 md:flex md:flex-wrap md:justify-center" aria-label="추천 질문">
        {SUGGESTIONS.map((q) => (
          <li key={q}>
            <button
              type="button"
              onClick={() => onPick(q)}
              className="h-full min-h-11 w-full rounded-full border border-line bg-white px-3 py-2 text-sm text-ink-muted transition-colors hover:border-dusty hover:text-ink md:px-4"
            >
              {q}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
