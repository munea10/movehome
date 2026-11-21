// 홈의 이미지 첨부를 StrictMode에서도 /image에 전달하는 탭 메모리 캐시.
import { checkSession, registerSessionPart, touchSession } from './session'

type PendingAsk = { question: string; imageName?: string; image?: File }

let pending: PendingAsk | null = null
let readByKey: { key: string; value: PendingAsk } | null = null
const listeners = new Set<() => void>()

export function subscribePendingAsk(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function getPendingAsk(key: string) {
  return pending ?? (readByKey?.key === key ? readByKey.value : null)
}

export function setPendingAsk(value: PendingAsk) {
  checkSession()
  pending = value
  readByKey = null
  touchSession()
  listeners.forEach((listener) => listener())
}

/** 렌더링 외부에서 현재 탐색 키로 전달을 확정한다. */
export function claimPendingAsk(key: string) {
  if (checkSession() || !pending) return
  readByKey = { key, value: pending }
  pending = null
  listeners.forEach((listener) => listener())
}

/** 전달받은 질문·사진을 한 번만 꺼내고 보관 중인 복사본(StrictMode용 포함)을 모두 지운다. */
export function consumePendingAsk(): PendingAsk | null {
  if (checkSession()) return null
  const value = pending ?? readByKey?.value ?? null
  pending = null
  readByKey = null
  listeners.forEach((listener) => listener())
  return value
}

const unregister = registerSessionPart({
  hasData: () => pending !== null || readByKey !== null,
  expire: () => {
    pending = null
    readByKey = null
    listeners.forEach((listener) => listener())
  },
})
import.meta.hot?.dispose(unregister)
