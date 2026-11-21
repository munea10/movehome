import { ArrowUp, ImagePlus, Trash2 } from 'lucide-react'
import { useId, useRef, useState, useSyncExternalStore, type FormEvent, type Ref } from 'react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/cn'
import { MAX_QUESTION, validateQuestion } from '@/lib/chat-store'
import { DISTRICTS } from '@/lib/conditions'
import { attachImage, effectiveDistrict, getImageState, removeAttachment, setImageDistrict, subscribeImage } from '@/lib/image-store'
import { formatFileSize, IMAGE_ACCEPT } from '@/lib/image-upload'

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
  const fileRef = useRef<HTMLInputElement>(null)
  const { attachment, previewUrl, attachError, checking, district } = useSyncExternalStore(subscribeImage, getImageState)
  const districtId = useId()
  const [attempted, setAttempted] = useState(false)
  // 사진이 있으면 질문 문장은 비워도 된다(안내문 요약 요청).
  const problem = attachment && text.trim() === '' ? null : validateQuestion(text)
  const tooLong = problem === 'too-long'
  const invalid = tooLong || (attempted && problem === 'empty')

  function submit(e?: FormEvent) {
    e?.preventDefault()
    if (busy || checking) return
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
          if (file) void attachImage(file)
        }}
      />
      {attachment && previewUrl && (
        <div className="mb-2 rounded-2xl border border-line bg-white p-2 pr-3">
        <div className="flex items-center gap-3">
          <img src={previewUrl} alt="첨부한 사진 미리보기" className="size-14 shrink-0 rounded-xl border border-line bg-canvas object-cover" />
          <p className="min-w-0 flex-1 text-sm text-ink-muted">
            사진 1장 · {attachment.type === 'image/png' ? 'PNG' : 'JPG'} · {formatFileSize(attachment.size)}
            <span className="block text-[13px] text-ink-subtle">보내면 사진은 화면에서 지워져요.</span>
          </p>
          <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => fileRef.current?.click()}>변경</Button>
          <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={removeAttachment} aria-label="첨부한 사진 삭제">
            <Trash2 aria-hidden className="size-4" /> 삭제
          </Button>
        </div>
        <div className="mt-2 flex flex-col gap-1 border-t border-line pt-2 sm:flex-row sm:items-center sm:gap-3">
          <label htmlFor={districtId} className="shrink-0 text-[13px] font-medium text-ink">배출 안내용 구·군 <span className="font-normal text-ink-subtle">(선택)</span></label>
          <select
            id={districtId}
            value={effectiveDistrict(district)}
            disabled={busy}
            onChange={(e) => setImageDistrict(e.target.value)}
            aria-describedby={`${districtId}-hint`}
            className="h-10 min-w-0 rounded-control border border-line-strong bg-white px-3 text-sm text-ink focus-visible:outline-brand"
          >
            <option value="">선택 안 함</option>
            {DISTRICTS.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <p id={`${districtId}-hint`} className="text-[12px] leading-snug text-ink-subtle">버릴 물건 사진이면 이 구·군 기준으로 안내해요. 고르지 않으면 필요할 때 물어봐요.</p>
        </div>
        </div>
      )}
      <div className={cn(
        'flex items-end gap-2 rounded-[1.5rem] border bg-white p-2 shadow-lift transition-colors focus-within:border-lavender',
        invalid ? 'border-coral' : 'border-line',
      )}>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          disabled={busy || checking}
          onClick={() => fileRef.current?.click()}
          aria-label="안내문 사진 첨부"
          className="size-11 shrink-0 rounded-full"
        >
          <ImagePlus aria-hidden className="size-5" />
        </Button>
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
          placeholder={attachment ? '사진에 대해 궁금한 점 (비워도 돼요)' : '부산 정착에 대해 물어보세요'}
          aria-describedby={hint ? `${hintId} ${privacyId}` : privacyId}
          aria-invalid={invalid}
          className="field-sizing-content block min-h-10 max-h-24 min-w-0 flex-1 resize-none overflow-y-auto bg-transparent px-2 py-2 text-base leading-6 text-ink placeholder:text-ink-muted focus:outline-none md:max-h-40"
        />
        <span className="shrink-0 self-end pb-3 text-xs tabular-nums text-ink-muted">
          <span className={cn(tooLong && 'font-semibold text-coral-ink')}>{text.length}</span> / {MAX_QUESTION}
        </span>
        <Button type="submit" size="icon" disabled={busy || checking || problem !== null} aria-label={attachment ? '사진과 질문 보내기' : '질문 보내기'} className="size-11 shrink-0 rounded-full">
          <ArrowUp aria-hidden className="size-5" />
        </Button>
      </div>
      {hint && (
        <p id={hintId} role={invalid ? 'alert' : 'status'} className={cn('mt-1.5 px-2 text-[13px]', invalid ? 'font-medium text-coral-ink' : 'text-ink-muted')}>
          {hint}
        </p>
      )}
      {attachError && <p role="alert" className="mt-1.5 px-2 text-[13px] font-medium text-coral-ink">{attachError}</p>}
      {checking && <p role="status" className="mt-1.5 px-2 text-[13px] text-ink-muted">사진을 확인하는 중이에요…</p>}
      <p id={privacyId} className="mt-1.5 px-2 text-[13px] leading-snug text-ink-muted">
        주민등록번호·전화번호·계좌번호는 입력하지 마세요. 안내문 사진은 JPG·PNG, 10MB 이하로 1장 올릴 수 있고, 개인정보가 보이면 가려 주세요.
      </p>
    </form>
  )
}
