// 세션 종료(B6, NFR-003): 이 브라우저의 생활 조건과 상담 대화를 서버와 모든 탭에서 지운다.
// 이 탭은 바로 비우고, 다른 탭은 서버가 확인한 뒤 비운다. 서버가 확인하지 못하면 다시 시도할 수 있다(서버 데이터는 30분 미사용 뒤 스스로 지워짐).
// 복원 정책: 30분 안에 새로고침하면 서버에 남은 생활 조건만 다시 불러온다(상담 대화는 화면 메모리에만 있어 되살리지 않는다).
// 세션을 끝내면 아무것도 되살리지 않는다. 브라우저를 닫으면 세션 쿠키도 사라진다.
import { useState, useSyncExternalStore } from 'react'
import { Button } from '@/components/ui/button'
import { endSession, getConditionsState, subscribeConditions } from '@/lib/conditions-store'

export function EndSessionControl({ compact = false }: { compact?: boolean }) {
  const { endFailed } = useSyncExternalStore(subscribeConditions, getConditionsState)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)

  async function end() {
    setBusy(true)
    setDone(false)
    const ok = await endSession()
    setBusy(false)
    setDone(ok)
  }

  return (
    <div className={compact ? 'flex flex-col items-end gap-1' : 'flex flex-col gap-2 rounded-xl border border-line bg-white px-4 py-3 text-sm'}>
      {!compact && (
        <p className="text-ink-muted">
          이 브라우저에서 입력한 생활 조건과 상담 대화를 서버와 열린 모든 탭에서 지워요. 30분 동안 이용하지 않아도 자동으로 지워져요.
        </p>
      )}
      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void end()} className={compact ? '' : 'self-start'}>
        {busy ? '지우는 중…' : endFailed ? '다시 지우기' : '내 정보 모두 지우기'}
      </Button>
      <p role="status" className="text-xs text-ink-muted">
        {endFailed ? '이 화면은 지웠지만 서버에서 지우지 못했어요. 다른 탭과 서버 기록은 30분 뒤 자동으로 지워지며, 다시 시도할 수 있어요.' : done ? '모두 지웠어요.' : ''}
      </p>
    </div>
  )
}
