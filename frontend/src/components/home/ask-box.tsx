import { ArrowUp, ImagePlus, X } from 'lucide-react'
import { useEffect, useId, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { Button } from '@/components/ui/button'
import { SessionInputGate } from '@/components/session-input-gate'
import { MAX_QUESTION, stageHomeQuestion } from '@/lib/chat-store'
import { cn } from '@/lib/cn'
import { ensureConditionsRestored } from '@/lib/conditions-store'
import { attachImage, getImageState, markAttachmentSentFromHome, removeAttachment, subscribeImage } from '@/lib/image-store'
import { IMAGE_ACCEPT } from '@/lib/image-upload'
import { registerSessionPart, scheduleSessionCheck } from '@/lib/session'

const FAQ = ['전입신고는 언제까지 해야 하나요?', '확정일자는 어디서 받나요?', '대형폐기물은 어떻게 버려요?', '청년이 받을 수 있는 혜택이 있나요?']

export function AskBox() {
  const navigate = useNavigate()
  const inputId = useId()
  const hintId = useId()
  const fileRef = useRef<HTMLInputElement>(null)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  // 첨부 사진은 상담과 같은 공통 저장소에 둔다: 같은 검증(형식·용량·손상·위장)을 거치고, 30분 미사용 때 함께 지워진다.
  const { attachment: image, previewUrl: preview, attachError, checking } = useSyncExternalStore(subscribeImage, getImageState)
  useEffect(() => { ensureConditionsRestored() }, [])

  // 아직 보내지 않은 질문도 세션 만료·종료 때 함께 지운다(NFR-003).
  const hasText = text !== ''
  useEffect(() => {
    if (!hasText) return
    const unregister = registerSessionPart({ hasData: () => true, expire: () => setText('') })
    scheduleSessionCheck()
    return unregister
  }, [hasText])

  const length = text.trim().length
  const tooLong = text.length > MAX_QUESTION
  const canSubmit = (length > 0 || image !== null) && !tooLong && !checking

  function pickImage(file: File | undefined) {
    if (!file) return
    setError(null)
    void attachImage(file)
  }

  function removeImage() {
    removeAttachment()
    if (fileRef.current) fileRef.current.value = ''
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (tooLong) return setError(`질문은 ${MAX_QUESTION}자 이내로 입력해 주세요.`)
    if (!canSubmit) return setError('질문을 입력하거나 사진을 첨부해 주세요.')
    // 사진은 공통 저장소에 남아 있고, 상담 화면에서 사용자가 확인한 뒤 보낸다. 질문 문장이 있으면 함께 보관한다.
    if (image) {
      markAttachmentSentFromHome()
      if (length > 0) stageHomeQuestion(text, true)
    } else if (!stageHomeQuestion(text)) {
      return
    }
    navigate(ROUTES.chat.path)
  }

  return (
    <div>
      <SessionInputGate>
      <form
        onSubmit={submit}
        className={cn(
          'rounded-[1.5rem] border bg-white/80 p-2 shadow-lift backdrop-blur-xl transition-colors',
          'focus-within:border-lavender',
          tooLong ? 'border-coral' : 'border-white',
        )}
      >
        <label htmlFor={inputId} className="sr-only">
          AI에게 질문하기
        </label>
        <textarea
          id={inputId}
          rows={2}
          autoComplete="off"
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            if (error) setError(null)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) submit(e)
          }}
          placeholder="예: 해운대구로 이사하면 전입신고는 어떻게 하나요?"
          aria-describedby={hintId}
          aria-invalid={tooLong}
          className="block w-full resize-none bg-transparent px-4 pt-3 text-[17px] leading-relaxed text-ink placeholder:text-ink-subtle focus:outline-none md:text-lg"
        />

        {image && preview && (
          <div className="mx-3 mt-1 inline-flex items-center gap-3 rounded-xl border border-line bg-sky-50 py-1.5 pl-1.5 pr-2">
            <img src={preview} alt="" className="size-10 rounded-lg object-cover" />
            <span className="text-sm text-ink">사진 1장</span>
            <button
              type="button"
              onClick={removeImage}
              aria-label="첨부 사진 삭제"
              className="grid size-8 place-items-center rounded-lg text-ink-muted hover:bg-white hover:text-ink"
            >
              <X className="size-4" />
            </button>
          </div>
        )}

        <div className="flex items-center gap-2 px-2 pb-1 pt-2">
          <input
            ref={fileRef}
            type="file"
            accept={IMAGE_ACCEPT}
            className="sr-only"
            tabIndex={-1}
            aria-hidden
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = '' // 같은 파일을 다시 고를 수 있게 한다.
              pickImage(file)
            }}
          />
          <Button variant="ghost" size="sm" onClick={() => fileRef.current?.click()} className="h-10">
            <ImagePlus aria-hidden className="size-[18px]" />
            <span>사진 첨부</span>
          </Button>
          <span className="ml-auto text-xs tabular-nums text-ink-subtle" aria-live="polite">
            <span className={cn(tooLong && 'font-semibold text-coral-ink')}>{text.length}</span> / {MAX_QUESTION}
          </span>
          <Button type="submit" size="icon" disabled={!canSubmit} aria-label="질문 보내기" className="size-11 rounded-full">
            <ArrowUp className="size-5" />
          </Button>
        </div>
      </form>

      <p id={hintId} role={error || attachError ? 'alert' : undefined} className={cn('mt-2.5 min-h-5 px-1 text-[13px]', error || attachError ? 'font-medium text-coral-ink' : 'text-ink-subtle')}>
        {error ?? attachError ?? (checking ? '사진을 확인하는 중이에요…' : '안내문·고지서 사진도 물어볼 수 있어요 · JPG/PNG, 10MB 이하')}
      </p>

      <div className="mt-3 flex flex-wrap gap-2">
        {FAQ.map((q) => (
          <button
            key={q}
            type="button"
            onClick={() => {
              setText(q)
              setError(null)
            }}
            className="rounded-full border border-line bg-white px-3.5 py-2 text-sm text-ink-muted transition-colors hover:border-dusty hover:text-ink"
          >
            {q}
          </button>
        ))}
      </div>
      </SessionInputGate>
    </div>
  )
}
