import { ArrowUp, ImagePlus, X } from 'lucide-react'
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { Button } from '@/components/ui/button'
import { MAX_QUESTION, stageHomeQuestion } from '@/lib/chat-store'
import { cn } from '@/lib/cn'
import { setPendingAsk } from '@/lib/pending-ask'

const MAX_IMAGE_BYTES = 10 * 1024 * 1024 // FR-012
const IMAGE_TYPES = ['image/jpeg', 'image/png']

const FAQ = ['전입신고는 언제까지 해야 하나요?', '확정일자는 어디서 받나요?', '대형폐기물은 어떻게 버려요?', '청년이 받을 수 있는 혜택이 있나요?']

export function AskBox() {
  const navigate = useNavigate()
  const inputId = useId()
  const hintId = useId()
  const fileRef = useRef<HTMLInputElement>(null)
  const [text, setText] = useState('')
  const [image, setImage] = useState<File | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const length = text.trim().length
  const tooLong = text.length > MAX_QUESTION
  const canSubmit = (length > 0 || image !== null) && !tooLong

  // 미리보기 URL은 메모리에만 두고, 교체·삭제·화면 이탈 시 해제한다.
  const previewRef = useRef<string | null>(null)
  useEffect(() => () => {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current)
  }, [])
  function setPreviewUrl(file: File | null) {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current)
    previewRef.current = file ? URL.createObjectURL(file) : null
    setPreview(previewRef.current)
  }

  function pickImage(file: File | undefined) {
    if (!file) return
    if (!IMAGE_TYPES.includes(file.type)) return setError('JPG 또는 PNG 사진만 올릴 수 있어요.')
    if (file.size > MAX_IMAGE_BYTES) return setError('사진은 10MB 이하만 올릴 수 있어요.')
    setError(null)
    setImage(file)
    setPreviewUrl(file)
  }

  function removeImage() {
    setImage(null)
    setPreviewUrl(null)
    if (fileRef.current) fileRef.current.value = ''
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (tooLong) return setError(`질문은 ${MAX_QUESTION}자 이내로 입력해 주세요.`)
    if (!canSubmit) return setError('질문을 입력하거나 사진을 첨부해 주세요.')
    if (image) {
      setPendingAsk({ question: text.trim(), image, imageName: image.name })
    } else if (!stageHomeQuestion(text)) {
      return
    }
    navigate(image ? ROUTES.image.path : ROUTES.chat.path)
  }

  return (
    <div>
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
            <span className="max-w-[180px] truncate text-sm text-ink">{image.name}</span>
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
            accept="image/jpeg,image/png"
            className="sr-only"
            tabIndex={-1}
            aria-hidden
            onChange={(e) => pickImage(e.target.files?.[0])}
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

      <p id={hintId} role={error ? 'alert' : undefined} className={cn('mt-2.5 min-h-5 px-1 text-[13px]', error ? 'font-medium text-coral-ink' : 'text-ink-subtle')}>
        {error ?? '안내문·고지서 사진도 물어볼 수 있어요 · JPG/PNG, 10MB 이하'}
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
    </div>
  )
}
