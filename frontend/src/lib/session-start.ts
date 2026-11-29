// 서버 세션 시작(C2·FR-005). 생활 조건 저장과 상담이 함께 쓴다.
// 같은 브라우저의 모든 탭에서 한 번에 하나씩 시작한다(Web Locks). 기다리는 사이 다른 탭이 시작했으면
// 그 세션 쿠키가 실려 가므로 서버는 같은 세션을 돌려준다(새로 만들지 않음). 세션 식별자는 응답 머리글로 이 탭에 묶인다.
// 묶인 세션이 서버에서 이미 끝났으면 서버가 새 세션을 만들고 끝난 세션을 알려 준다(client → session.noteResponseSession).
// 시작마다 일회용 값을 만들어 같은 브라우저의 다른 탭에 알린다(C2 4차). 다른 탭이 종료하면 그 값을 서버에 넘겨,
// 종료 전에 시작한 이 시작이 늦게 끝나도(쿠키가 늦게 와도) 그 세션을 쓸 수 없게 한다. 시작 값은 세션 토큰이 아니다.
import { isMockEnabledFor } from '@/api/mock-config'
import { fetchSessionConditions, revokeSessionStarts, startServerSession } from '@/api/session'
import { beginStart, currentSession, finishStart, generationSettled, newStartValue, registerGenerationCheck, registerStartRevoker, withSessionLock } from './session'

/** always: 이미 묶인 세션이 있어도 서버에 확인한다(저장 전. 끝난 세션이면 새 세션으로 바뀐다). */
export function ensureServerSession(signal?: AbortSignal, { always = false } = {}): Promise<string | null> {
  return withSessionLock(async () => {
    await generationSettled() // 초기화 뒤 새 세대를 받는 중이면 그 뒤에 시작한다(빈 세대로 시작해 거부되지 않게)
    if (!always && currentSession()) return currentSession()
    // 잠금 안에서 알린다: 잠금을 기다리는 동안(그 사이 종료가 끝날 수 있음)의 시작은 종료 전 시작이 아니다.
    const start = newStartValue()
    beginStart(start)
    try {
      await startServerSession({ signal, start })
    } finally {
      finishStart(start)
    }
    return currentSession()
  })
}

// Mock 세션은 탭 메모리에만 있어 무효화할 서버 시작이 없다.
registerStartRevoker((starts) => {
  if (!isMockEnabledFor('session')) void revokeSessionStarts(starts).catch(() => undefined)
})
// 초기화로 세대를 잃으면(데이터는 이미 지운 뒤) 조건 조회로 새 세대를 받는다. Mock 세션은 세대가 없다.
registerGenerationCheck(() => (isMockEnabledFor('session') ? Promise.resolve() : fetchSessionConditions()))
