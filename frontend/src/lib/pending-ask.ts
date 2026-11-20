// 홈 질문창 → 상담/이미지 화면으로 질문을 넘기는 메모리 전달용 저장소.
// URL·localStorage에 남기지 않고(개인정보 최소화), 한 번 읽으면 비운다.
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
