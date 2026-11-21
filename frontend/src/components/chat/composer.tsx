import { ArrowUp } from 'lucide-react'
import { useId, useState, type FormEvent, type Ref } from 'react'
import { Link } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/cn'
import { MAX_QUESTION, validateQuestion } from '@/lib/chat-store'

type ComposerProps = {
  text: string
  onChange: (text: string) => void
  onSend: (text: string) => boolean
  busy: boolean
  inputRef: Ref<HTMLTextAreaElement>
}

export function Composer({ text, onChange, onSend, busy, inputRef }: ComposerProps) {
  const inputId = useId()
  const hintId = useId()
  const privacyId = useId()
  const [attempted, setAttempted] = useState(false)
  const problem = validateQuestion(text)
  const tooLong = problem === 'too-long'
  const invalid = tooLong || (attempted && problem === 'empty')

  function submit(e?: FormEvent) {
    e?.preventDefault()
    if (busy) return
    if (problem) {
      setAttempted(true)
      return
    }
    if (onSend(text)) setAttempted(false)
  }

  const hint = tooLong
    ? `${MAX_QUESTION}자를 넘으면 보낼 수 없어요. ${text.length - MAX_QUESTION}자를 줄여 주세요.`
    : invalid ? '질문을 입력해 주세요.' : busy ? '답변이 끝나면 다음 질문을 보낼 수 있어요.' : null

  return (
    <form onSubmit={submit} className="mx-auto w-full max-w-[820px]">
      <div className={cn(
        'flex items-end gap-2 rounded-[1.5rem] border bg-white p-2 shadow-lift transition-colors focus-within:border-lavender',
        invalid ? 'border-coral' : 'border-line',
      )}>
        <label htmlFor={inputId} className="sr-only">AI에게 질문하기</label>
        <textarea
          id={inputId}
          ref={inputRef}
          rows={1}
          value={text}
          autoComplete="off"
          onChange={(e) => {
            setAttempted(false)
            onChange(e.target.value)
          }}
          onKeyDown={(e) => {
            // 한글 조합 중 Enter는 글자 확정에 사용한다.
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) submit(e)
          }}
          placeholder="부산 정착에 대해 물어보세요"
          aria-describedby={hint ? `${hintId} ${privacyId}` : privacyId}
          aria-invalid={invalid}
          className="field-sizing-content block min-h-10 max-h-24 min-w-0 flex-1 resize-none overflow-y-auto bg-transparent px-2 py-2 text-base leading-6 text-ink placeholder:text-ink-muted focus:outline-none md:max-h-40"
        />
        <span className="shrink-0 self-end pb-3 text-xs tabular-nums text-ink-muted">
          <span className={cn(tooLong && 'font-semibold text-coral-ink')}>{text.length}</span> / {MAX_QUESTION}
        </span>
        <Button type="submit" size="icon" disabled={busy || problem !== null} aria-label="질문 보내기" className="size-11 shrink-0 rounded-full">
          <ArrowUp aria-hidden className="size-5" />
        </Button>
      </div>
      {hint && (
        <p id={hintId} role={invalid ? 'alert' : 'status'} className={cn('mt-1.5 px-2 text-[13px]', invalid ? 'font-medium text-coral-ink' : 'text-ink-muted')}>
          {hint}
        </p>
      )}
      <p id={privacyId} className="mt-1.5 px-2 text-[13px] leading-snug text-ink-muted">
        주민등록번호·전화번호·계좌번호는 입력하지 마세요.{' '}
        <Link to={ROUTES.image.path} className="font-semibold text-brand underline underline-offset-2">안내문 사진으로 질문하기</Link>
      </p>
    </form>
  )
}
