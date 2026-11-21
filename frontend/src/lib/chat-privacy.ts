// 정의한 형식의 전화번호·주민번호 또는 문맥으로 확인 가능한 계좌번호만 가린다.
// 주소·날짜·금액에 쓰이는 숫자 전체를 개인정보로 간주하지 않는다.
const RESIDENT_NUMBER = /(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)/g
const PHONE_NUMBER = /(?<!\d)(?:01[016789]|02|0[3-6][1-5]|070|050[2-8])[- ]?\d{3,4}[- ]?\d{4}(?!\d)/g
const ACCOUNT_NUMBER = /((?:은행\s*)?계좌(?:\s*번호)?\s*(?:[:：=]|는|은)?\s*)(\d(?:-?\d){9,15})(?!-?\d)/g
const HIDDEN = '[번호 숨김]'

export function maskChatText(text: string): string {
  return text
    .replace(ACCOUNT_NUMBER, '$1' + HIDDEN)
    .replace(RESIDENT_NUMBER, HIDDEN)
    .replace(PHONE_NUMBER, HIDDEN)
}
