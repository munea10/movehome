import { RotateCcw } from 'lucide-react'
import { EndSessionControl } from '@/components/session/end-session'
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import { useLocation } from 'react-router-dom'
import { ROUTES } from '@/app/routes'
import { Composer } from '@/components/chat/composer'
import { MessageList } from '@/components/chat/message-list'
import { Welcome } from '@/components/chat/welcome'
import { Button } from '@/components/ui/button'
import {
  acceptHomeQuestion, askChat, askImage, chooseDistrict, dismissHomeQuestion, getChatState, resetChat, retryChat, sendHomeQuestion,
  setChatDraft, subscribeChat,
} from '@/lib/chat-store'
import { ensureConditionsRestored } from '@/lib/conditions-store'
import { SessionInputGate } from '@/components/session-input-gate'
import { getImageState, subscribeImage } from '@/lib/image-store'

/** UI-01 AI 정착 상담 (FR-001~005). */
export function ChatPage() {
  const { key } = useLocation()
  const { turns, draft, homeQuestions, notice, revision } = useSyncExternalStore(subscribeChat, getChatState)
  const { attachment } = useSyncExternalStore(subscribeImage, getImageState)
  const viewportRef = useRef<HTMLDivElement>(null)
  const messagesRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const resetButtonRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const followsLatest = useRef(true)
  const busy = turns.at(-1)?.status === 'pending'
  const hasContent = turns.length > 0 || draft !== '' || homeQuestions.length > 0 || attachment !== null

  function scrollToLatest() {
    const panel = messagesRef.current
    if (panel && followsLatest.current) panel.scrollTop = panel.scrollHeight
  }

  useEffect(() => {
    if (acceptHomeQuestion()) followsLatest.current = true
  }, [key])

  useLayoutEffect(scrollToLatest, [turns, homeQuestions])

  // 사진 배출 안내의 기본 구·군은 저장한 생활 조건을 쓴다. 새로고침 뒤에도 서버 세션에서 불러온다.
  useEffect(() => { ensureConditionsRestored() }, [])

  useEffect(() => {
    const panel = messagesRef.current
    if (!panel) return
    const observer = new ResizeObserver(scrollToLatest)
    observer.observe(panel)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const viewport = window.visualViewport
    const page = viewportRef.current
    if (!viewport || !page) return
    function resize() {
      if (viewport && page && viewport.scale === 1) {
        page.style.setProperty('--chat-viewport', `${viewport.height}px`)
      }
    }
    resize()
    viewport.addEventListener('resize', resize)
    return () => viewport.removeEventListener('resize', resize)
  }, [])

  useEffect(() => {
    if (!hasContent && dialogRef.current?.open) {
      dialogRef.current.close('cancel')
    }
  }, [hasContent])

  function afterSend(sent: boolean, focusInput = true) {
    if (!sent) return false
    followsLatest.current = true
    if (focusInput) inputRef.current?.focus({ preventScroll: true })
    else messagesRef.current?.focus({ preventScroll: true })
    return true
  }

  function closeResetDialog() {
    if (dialogRef.current?.returnValue === 'reset') {
      resetChat()
      followsLatest.current = true
      requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
    } else {
      const target = resetButtonRef.current?.isConnected ? resetButtonRef.current : inputRef.current
      target?.focus({ preventScroll: true })
    }
  }

  return (
    <div
      ref={viewportRef}
      className="flex h-[calc(var(--chat-viewport,100dvh)-65px)] min-h-[230px] flex-col bg-canvas md:h-[calc(var(--chat-viewport,100dvh)-73px)]"
    >
      <div className="mx-auto flex w-full max-w-[820px] shrink-0 items-center justify-between gap-3 px-5 pb-2 pt-4 md:px-8 md:pb-3 md:pt-6">
        <h1 className="text-2xl font-bold tracking-[-0.02em] md:text-3xl">{ROUTES.chat.title}</h1>
        {hasContent && (
          <Button
            size="sm"
            variant="outline"
            onClick={(event) => {
              const dialog = dialogRef.current
              if (!dialog) return
              resetButtonRef.current = event.currentTarget
              dialog.returnValue = 'cancel'
              dialog.showModal()
            }}
          >
            <RotateCcw aria-hidden className="size-4" /> 새 대화
          </Button>
        )}
        <EndSessionControl compact />
      </div>

      <div
        ref={messagesRef}
        role="region"
        aria-label="상담 메시지"
        tabIndex={0}
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain focus-visible:outline-offset-[-3px]"
        onScroll={(e) => {
          const panel = e.currentTarget
          followsLatest.current = panel.scrollHeight - panel.scrollTop - panel.clientHeight <= 48
        }}
      >
        <div className="mx-auto w-full max-w-[820px] px-5 pb-4 pt-2 md:px-8">
          {turns.length === 0 ? (
            <Welcome onPick={(question) => afterSend(askChat(question), false)} notice={notice} />
          ) : (
            <MessageList turns={turns} onRetry={(id) => afterSend(retryChat(id), false)} onChooseDistrict={(id, district) => afterSend(chooseDistrict(id, district), false)} busy={busy} />
          )}
          {homeQuestions.length > 0 && (
            <section aria-label="홈에서 보낸 질문" className="mt-4 space-y-2">
              <p role="status" className="text-sm text-ink-muted">
                {busy ? '홈에서 보낸 질문을 보관했어요. 답변이 끝나면 보낼 수 있어요.' : '홈에서 보낸 질문을 보낼 수 있어요. 입력창의 초안은 그대로 남아요.'}
              </p>
              {homeQuestions.map((question) => (
                <div key={question.id} className="rounded-xl border border-line bg-white p-3">
                  <p className="whitespace-pre-wrap break-words text-sm text-ink">{question.text}</p>
                  {question.image && (
                    <p className="mt-1 text-[13px] text-ink-muted">
                      {attachment ? '입력창에 첨부한 사진과 함께 보내요.' : '사진이 지워져서 보낼 수 없어요. 사진을 다시 첨부해 주세요.'}
                    </p>
                  )}
                  <div className="mt-2 flex flex-wrap gap-2">
                    <Button size="sm" disabled={busy || (question.image === true && !attachment)} onClick={() => afterSend(sendHomeQuestion(question.id), false)}>
                      홈 질문 보내기
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => {
                      dismissHomeQuestion(question.id)
                      inputRef.current?.focus({ preventScroll: true })
                    }}>
                      홈 질문 지우기
                    </Button>
                  </div>
                </div>
              ))}
            </section>
          )}
        </div>
      </div>

      <div className="shrink-0 border-t border-line/70 bg-canvas px-5 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2 md:px-8">
        <SessionInputGate>
        <Composer
          key={revision}
          text={draft}
          onChange={setChatDraft}
          onSend={(question) => afterSend(attachment ? askImage(question, 'draft') : askChat(question, 'draft'))}
          busy={busy}
          inputRef={inputRef}
        />
        </SessionInputGate>
      </div>

      <dialog
        ref={dialogRef}
        onClose={closeResetDialog}
        aria-labelledby="reset-chat-title"
        aria-describedby="reset-chat-description"
        className="m-auto w-[calc(100%-2.5rem)] max-w-sm rounded-card border border-line bg-white p-5 text-ink shadow-lift backdrop:bg-ink/35"
      >
        <h2 id="reset-chat-title" className="text-lg font-bold">새 대화를 시작할까요?</h2>
        <p id="reset-chat-description" className="mt-2 text-sm leading-relaxed text-ink-muted">
          이 화면의 대화, 입력 중인 초안, 첨부한 사진, 홈에서 보낸 질문을 지워요. 기다리는 답변이 있다면 요청도 취소해요.
        </p>
        <form method="dialog" className="mt-4 flex justify-end gap-2">
          <Button type="submit" value="cancel" variant="outline" size="sm">취소</Button>
          <Button type="submit" value="reset" size="sm">지우기</Button>
        </form>
      </dialog>
    </div>
  )
}
