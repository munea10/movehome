// 홈의 이미지 첨부를 StrictMode에서도 /image에 전달하는 메모리 캐시.
// 상담 텍스트는 chat-store에서 별도로 전달한다.
type PendingAsk = { question: string; imageName?: string; image?: File }

let pending: PendingAsk | null = null
let readByKey: { key: string; value: PendingAsk } | null = null

export function setPendingAsk(value: PendingAsk) {
  pending = value
}

/** 같은 화면이 다시 렌더링돼도 값이 유지되도록 location.key 기준으로 한 번만 꺼낸다. */
export function takePendingAsk(key: string): PendingAsk | null {
  if (readByKey?.key === key) return readByKey.value
  if (!pending) return null
  readByKey = { key, value: pending }
  pending = null
  return readByKey.value
}

export function clearPendingAsk() {
  pending = null
  readByKey = null
}
