import { useState, useSyncExternalStore, type ReactNode } from 'react'
import { isMockEnabledFor } from '@/api/mock-config'
import { fetchSessionConditions } from '@/api/session'
import { currentGeneration, subscribeGeneration } from '@/lib/session'

export function SessionInputGate({ children }: { children: ReactNode }) {
  const generation = useSyncExternalStore(subscribeGeneration, currentGeneration)
  const ready = isMockEnabledFor('session') || Boolean(generation && generation !== 'none')
  const [checking, setChecking] = useState(false)

  async function reconnect() {
    setChecking(true)
    try {
      await fetchSessionConditions()
    } catch {
      // 연결이 확인될 때까지 입력을 잠근다.
    } finally {
      setChecking(false)
    }
  }

  return (
    <>
      <fieldset disabled={!ready} className="contents">{children}</fieldset>
      {!ready && (
        <p className="px-1 py-2 text-sm text-ink-muted" role="status">
          세션 확인 후 입력할 수 있어요.{' '}
          <button type="button" className="underline" disabled={checking} onClick={() => void reconnect()}>
            {checking ? '확인 중…' : '다시 확인'}
          </button>
        </p>
      )}
    </>
  )
}
