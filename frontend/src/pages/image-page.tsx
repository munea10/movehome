import { ImagePlus, RotateCcw, Send, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { isMockEnabledFor } from '@/api/mock-config'
import { ImageAnswer } from '@/components/image/image-result'
import { Button } from '@/components/ui/button'
import { MockBadge } from '@/components/ui/mock-badge'
import { MAX_QUESTION } from '@/lib/chat-store'
import { cn } from '@/lib/cn'
import {
  attachImage, getImageState, importPendingAsk, isImageBusy, isRetryableImageTurn, removeAttachment, resetImage,
  retryImage, sendImage, setImageDraft, subscribeImage, type ImageNotice,
} from '@/lib/image-store'
import { formatFileSize, IMAGE_ACCEPT } from '@/lib/image-upload'
import { checkSession } from '@/lib/session'

const NOTICE_TEXT: Record<Exclude<ImageNotice, null>, string> = {
  idle: '30분 동안 사용하지 않아 사진과 결과를 지웠어요.',
  'session-expired': '세션이 만료되어 사진과 결과를 지웠어요.',
}

/** 사진으로 질문하기(FR-012·013): 안내문 사진을 올리고 제목·핵심 내용·기한·준비물 요약을 받는다. */
export function ImagePage() {
  const { draft, attachment, previewUrl: preview, attachError, checking, turns, fromHome, notice, revision } = useSyncExternalStore(subscribeImage, getImageState)
  const fileRef = useRef<HTMLInputElement>(null)
  const [problem, setProblem] = useState<{ revision: number; text: string }>()
  const busy = isImageBusy()
  const mock = isMockEnabledFor('image')
  const tooLong = draft.length > MAX_QUESTION
  const hasData = draft !== '' || attachment !== null || turns.length > 0
  const shownProblem = problem?.revision === revision ? problem.text : null
  const last = turns.at(-1)

  // 홈에서 넘어온 사진은 첨부만 하고, 보내기는 사용자가 확인한 뒤에 한다.
  useEffect(() => {
    checkSession()
    importPendingAsk()
  }, [])

  function submit() {
    const outcome = sendImage()
    if (outcome.kind === 'no-image') setProblem({ revision, text: '분석할 사진을 먼저 올려 주세요.' })
    else if (outcome.kind === 'too-long') setProblem({ revision, text: `질문은 ${MAX_QUESTION}자 이내로 입력해 주세요.` })
    else setProblem(undefined)
  }

  return (
    <div className="bg-canvas">
      <div className="mx-auto max-w-[820px] px-5 py-8 md:px-8 md:py-12">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="text-3xl font-bold tracking-[-0.02em] md:text-4xl">사진으로 질문하기</h1>
          {hasData && (
            <Button size="sm" variant="outline" onClick={resetImage}>
              <RotateCcw aria-hidden className="size-4" /> 새로 시작
            </Button>
          )}
        </div>
        <p className="mt-3 text-[15px] leading-relaxed text-ink-muted">
          받은 안내문·고지서·가정통신문 사진을 올리면 제목, 핵심 내용, 기한, 준비물을 정리해 드려요. 사진은 JPG 또는 PNG, 10MB 이하로 1장만 올릴 수 있어요.
        </p>

        <div className="mt-4 space-y-2 rounded-xl border border-line bg-white px-4 py-3 text-[13px] leading-relaxed text-ink-muted">
          <p>주민등록번호·전화번호·계좌번호·얼굴이 보이면 가리고 올려 주세요. 사진은 현재 탭 메모리에만 두고 분석 요청 뒤에는 화면에서 지워요. 30분 동안 사용하지 않으면 사진과 결과가 지워져요.</p>
          <p>
            {mock
              ? '지금은 개발용 예시 단계예요. 사진을 분석하지 않고, 사진은 이 브라우저 밖으로 전송되지 않아요.'
              : '사진은 분석을 위해 서버로 전송돼요.'}
          </p>
        </div>

        {notice && <p role="status" className="mt-4 rounded-xl border border-line bg-sky-50 px-4 py-2.5 text-sm text-ink-muted">{NOTICE_TEXT[notice]}</p>}

        <form
          aria-label="사진 질문 입력"
          noValidate
          onSubmit={(e) => { e.preventDefault(); submit() }}
          className="mt-6 rounded-card border border-line bg-white p-5 shadow-soft md:p-7"
        >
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

          <h2 className="text-lg font-bold">1. 사진 올리기</h2>
          {attachment && preview ? (
            <div className="mt-3 flex flex-col gap-4 sm:flex-row sm:items-start">
              <img src={preview} alt="올린 사진 미리보기" className="max-h-60 w-full rounded-xl border border-line bg-canvas object-contain sm:w-60" />
              <div className="flex flex-col gap-2">
                <p className="text-sm text-ink-muted">
                  {fromHome && '홈에서 가져온 사진이에요. '}사진 1장 · {attachment.type === 'image/png' ? 'PNG' : 'JPG'} · {formatFileSize(attachment.size)}
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" disabled={busy} onClick={() => fileRef.current?.click()}>
                    <ImagePlus aria-hidden className="size-4" /> 사진 변경
                  </Button>
                  <Button variant="ghost" size="sm" disabled={busy} onClick={removeAttachment} aria-label="첨부한 사진 삭제">
                    <Trash2 aria-hidden className="size-4" /> 삭제
                  </Button>
                </div>
              </div>
            </div>
          ) : (
            <div className="mt-3">
              <Button variant="outline" size="lg" disabled={busy || checking} onClick={() => fileRef.current?.click()}>
                <ImagePlus aria-hidden className="size-5" /> {checking ? '사진 확인 중…' : '사진 선택'}
              </Button>
              <p className="mt-2 text-[13px] text-ink-subtle">아직 선택한 사진이 없어요.</p>
            </div>
          )}
          {checking && attachment && <p role="status" className="mt-2 text-sm text-ink-muted">새 사진을 확인하는 중이에요…</p>}
          {attachError && <p role="alert" className="mt-3 text-[13px] font-medium text-coral-ink">{attachError}</p>}

          <h2 className="mt-6 text-lg font-bold">2. 궁금한 점 <span className="text-sm font-medium text-ink-subtle">(선택)</span></h2>
          <label htmlFor="image-question" className="sr-only">사진에 대해 궁금한 점</label>
          <textarea
            id="image-question"
            rows={2}
            autoComplete="off"
            value={draft}
            disabled={busy}
            onChange={(e) => setImageDraft(e.target.value)}
            placeholder="예: 언제까지 무엇을 내야 하나요?"
            aria-invalid={tooLong}
            className={cn('mt-2 block w-full resize-none rounded-control border bg-white px-4 py-3 text-base leading-relaxed text-ink placeholder:text-ink-muted focus-visible:outline-brand', tooLong ? 'border-coral' : 'border-line-strong')}
          />
          <p className={cn('mt-1 text-right text-xs tabular-nums', tooLong ? 'font-semibold text-coral-ink' : 'text-ink-subtle')} aria-live="polite">{draft.length} / {MAX_QUESTION}</p>

          {shownProblem && <p role="alert" className="mt-2 text-[13px] font-medium text-coral-ink">{shownProblem}</p>}
          <Button type="submit" size="lg" disabled={busy || checking} className="mt-4 w-full sm:w-auto sm:min-w-48">
            <Send aria-hidden className="size-5" /> {busy ? '분석 중…' : '사진 분석 요청'}
          </Button>
        </form>

        <section aria-labelledby="image-results" aria-busy={busy} className="mt-8">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="image-results" className="text-xl font-bold">분석 결과</h2>
            {mock && turns.length > 0 && <MockBadge />}
          </div>
          <div role="log" aria-live="polite" className="mt-4 flex flex-col gap-6">
            {turns.length === 0 && (
              <p className="rounded-card border border-dashed border-line-strong bg-white p-8 text-center text-ink-muted">사진을 올리고 ‘사진 분석 요청’을 누르면 결과가 여기에 표시돼요.</p>
            )}
            {turns.map((turn) => (
              <div key={turn.id} className="flex flex-col gap-3">
                <div className="flex justify-end">
                  <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand px-4 py-3 text-[15px] leading-relaxed text-white md:max-w-[75%]">
                    <span className="sr-only">내 요청: </span>
                    사진 1장 {turn.query ? `· ${turn.query}` : '· 안내문 요약 요청'}
                  </p>
                </div>
                <ImageAnswer turn={turn} onRetry={!busy && last?.id === turn.id && isRetryableImageTurn(turn) ? () => retryImage(turn.id) : undefined} />
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  )
}
