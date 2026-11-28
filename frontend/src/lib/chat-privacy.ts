// 개인정보 번호 가리기(AI-REQ-03). 서버 app/privacy.py와 같은 규칙이다(서버가 기준이고 화면·전송 전의 보조).
// - 원문과 검출용 표현을 나눈다. 검출용 표현에서는 보이지 않는 문자를 지우고, 모든 유니코드 숫자를 0~9로 바꾸고,
//   글자·숫자가 아닌 문자(공백·문장부호·기호·줄바꿈)는 종류·길이와 관계없이 구분자로 본다. 가릴 범위는 원문 위치로 되돌린다.
// - 숫자 묶음의 모양(전화 국번·주민번호 생년월일·카드 Luhn)과 앞 문맥어(전화·계좌·은행명 등)로 판정한다.
//   날짜·금액·기간·시각·조문 번호는 그대로 둔다. 숫자 뒤의 '일·원' 같은 단위로 예외를 두지 않는다.
// 한계: 숫자를 글자로 쓴 경우(공일공), 글자를 숫자 사이에 끼운 경우, 이름·주소 등 번호가 아닌 개인정보는 가리지 않는다.
export const HIDDEN = '[번호 숨김]'

const IGNORABLE: [number, number][] = [
  [0x00ad, 0x00ad], [0x034f, 0x034f], [0x061c, 0x061c], [0x115f, 0x1160], [0x17b4, 0x17b5], [0x180b, 0x180f],
  [0x200b, 0x200f], [0x202a, 0x202e], [0x2060, 0x206f], [0x2800, 0x2800], [0x3164, 0x3164], [0xfe00, 0xfe0f],
  [0xfeff, 0xfeff], [0xffa0, 0xffa0], [0xfff0, 0xfff8], [0x1bca0, 0x1bca3], [0x1d173, 0x1d17a], [0xe0000, 0xe0fff],
]
const CONTEXT = /(전화|연락|휴대폰|핸드폰|폰|번호|계좌|은행|뱅크|입금|송금|주민|생년월일|카드|tel|phone|account)/i
const BANKS = /(국민|신한|우리|하나|농협|기업|산업|수협|부산|경남|대구|광주|전북|제주|SC제일|씨티|우체국|새마을금고|신협|카카오|케이뱅크|토스|KB|NH|IBK)(은행|뱅크)?$/i
const PHONE = /^(?:01[016789]\d{7,8}|02\d{7,8}|0[3-6][1-5]\d{7,8}|070\d{7,8}|050[2-8]\d{7,8}|080\d{7}|1[5-8]\d{6}|82(?:0?1[016789]\d{7,8}|0?2\d{7,8}|0?[3-6][1-5]\d{7,8}|0?70\d{7,8}))$/
const ACCOUNT_JOIN = /^\s{0,2}[-‐‑‒–—―−－⎯ㅡ.·]?\s{0,2}$/
const DASH_LETTERS = new Set(['ㅡ', 'ㅣ', 'ー', 'ｰ', '〜'])
const MAX_WINDOW = 16
const CONTEXT_CHARS = 16

const isIgnorable = (ch: string) => {
  const code = ch.codePointAt(0) ?? 0
  return /\p{Cf}/u.test(ch) || IGNORABLE.some(([lo, hi]) => code >= lo && code <= hi)
}

/** 유니코드 숫자(전각·아랍·수학 기호·원문자 등)를 0~9로. 숫자가 아니면 null */
function digitOf(ch: string): string | null {
  if (ch >= '0' && ch <= '9') return ch
  if (!/\p{N}/u.test(ch)) return null
  const circled = '⓪①②③④⑤⑥⑦⑧⑨'.indexOf(ch)
  if (circled >= 0) return String(circled)
  const normalized = ch.normalize('NFKC')
  if (/^[0-9]$/.test(normalized)) return normalized
  const code = ch.codePointAt(0) ?? 0
  // 10개씩 이어진 십진 숫자 묶음(아랍-인도 숫자 등): 블록의 0을 찾는다.
  for (let zero = code; zero > code - 10; zero--) {
    const candidate = String.fromCodePoint(zero)
    if (/\p{Nd}/u.test(candidate) && !/\p{Nd}/u.test(String.fromCodePoint(zero - 1))) return String(code - zero)
  }
  return null
}

/** 검출용 표현과 그 각 글자의 원문 위치 */
function view(text: string): { chars: string; where: number[] } {
  let chars = ''
  const where: number[] = []
  let index = 0
  for (const ch of text) {
    const at = index
    index += ch.length
    if (isIgnorable(ch) || /\p{M}/u.test(ch)) continue
    const digit = digitOf(ch)
    if (digit !== null) chars += digit
    else if (/\p{L}/u.test(ch) && !DASH_LETTERS.has(ch)) chars += ch
    else chars += ' '
    where.push(at)
  }
  return { chars, where }
}

const isResident = (d: string) => {
  if (d.length !== 13) return false
  const month = Number(d.slice(2, 4))
  const day = Number(d.slice(4, 6))
  return month >= 1 && month <= 12 && day >= 1 && day <= 31 && '12345678'.includes(d[6])
}

const luhn = (d: string) => {
  let total = 0
  for (let i = 0; i < d.length; i++) {
    let n = Number(d[d.length - 1 - i]) * (i % 2 ? 2 : 1)
    if (n > 9) n -= 9
    total += n
  }
  return total % 10 === 0
}

function isDate(groups: string[]): boolean {
  const first = groups[0]
  if (first.length === 4 && ['19', '20'].includes(first.slice(0, 2))) return groups.slice(1, 3).every((g) => g.length <= 2)
  return groups.length === 1 && first.length === 8 && ['19', '20'].includes(first.slice(0, 2)) &&
    Number(first.slice(4, 6)) >= 1 && Number(first.slice(4, 6)) <= 12 && Number(first.slice(6, 8)) >= 1 && Number(first.slice(6, 8)) <= 31
}

function strong(groups: string[], plus: boolean): boolean {
  const d = groups.join('')
  const singles = groups.length > 3 && groups.every((g) => g.length === 1)
  if (isDate(groups) && !singles) return false
  if (d[0] === '1' && d.length === 8 && PHONE.test(d)) {
    const lengths = groups.map((g) => g.length).join(',')
    return lengths === '8' || lengths === '4,4' || singles
  }
  if (PHONE.test(d) || (plus && PHONE.test('82' + d.replace(/^0+/, '')))) {
    return groups.length <= 3 || singles || groups.every((g) => g.length <= 4)
  }
  if (isResident(d)) {
    const lengths = groups.map((g) => g.length)
    const joined = lengths.join(',')
    return joined === '13' || joined === '6,7' || singles || (lengths.at(-1) === 7 && lengths.slice(0, -1).reduce((a, b) => a + b, 0) === 6)
  }
  return d.length >= 13 && d.length <= 19 && luhn(d) && (groups.length === 1 || groups.slice(0, -1).every((g) => g.length === 4))
}

/** 시각처럼 보여도 번호로 볼 근거: 휴대전화 앞자리·전체 길이, 또는 앞의 번호 문맥어 */
const numberSignal = (d: string, before: string) =>
  (/^01[016789]/.test(d) && d.length >= 10 && d.length <= 11) || CONTEXT.test(before) || BANKS.test(before.replace(/ /g, ''))

/** 1,000,000 같은 천 단위 쉼표 금액 */
const thousands = (groups: string[], joins: string[]) =>
  groups.length >= 2 && groups[0].length >= 1 && groups[0].length <= 3 && groups.slice(1).every((g) => g.length === 3) && joins.every((j) => j.trim() === ',')

function weak(groups: string[], before: string, joins: string[]): boolean {
  const d = groups.join('')
  if (isDate(groups) || thousands(groups, joins)) return false
  if ((CONTEXT.test(before) || BANKS.test(before.replace(/ /g, ''))) && d.length >= 8) return true
  return d.length >= 10 && d.length <= 16 && groups.length >= 3 && groups.length <= 5 &&
    groups.every((g) => g.length >= 2 && g.length <= 8) && joins.every((j) => ACCOUNT_JOIN.test(j))
}

/** 가릴 원문 범위 [시작, 끝) */
export function findSensitive(text: string): [number, number][] {
  const { chars, where } = view(text)
  const found: [number, number][] = []
  const ends = (k: number) => where[k] + (text.codePointAt(where[k])! > 0xffff ? 2 : 1)
  for (const span of chars.matchAll(/\d[\d ]*\d|\d/g)) {
    const base = span.index ?? 0
    const groups = [...span[0].matchAll(/\d+/g)].map((m) => [base + (m.index ?? 0), base + (m.index ?? 0) + m[0].length] as const)
    const covered = groups.map(() => false)
    // 연·월·일 세 묶음은 날짜로 보고 다른 번호의 창에 넣지 않는다(서버 app/privacy.py와 같은 규칙).
    for (let k = 0; k + 2 < groups.length; k++) {
      const [y, m, d] = groups.slice(k, k + 3).map(([a, b]) => chars.slice(a, b))
      if (y.length === 4 && ['19', '20'].includes(y.slice(0, 2)) && m.length <= 2 && d.length <= 2 &&
        Number(m) >= 1 && Number(m) <= 12 && Number(d) >= 1 && Number(d) <= 31) covered[k] = covered[k + 1] = covered[k + 2] = true
    }
    for (const pass of ['strong', 'weak'] as const) {
      let i = 0
      while (i < groups.length) {
        if (covered[i]) { i++; continue }
        let limit = i
        while (limit < groups.length && limit - i < MAX_WINDOW && !covered[limit]) limit++
        let hit = 0
        for (let j = limit; j > i; j--) {
          const parts = groups.slice(i, j).map(([a, b]) => chars.slice(a, b))
          const joins = groups.slice(i, j - 1).map(([, end], k) => text.slice(ends(end - 1), where[groups[i + k + 1][0]]))
          const start = groups[i][0]
          // 시각(19:00) 모양이라도 휴대전화 번호 앞자리이거나 번호 문맥이면 번호를 우선한다.
          const timelike = joins.some((x, k) => /[:：]/.test(x) && parts[k].length <= 2 && parts[k + 1].length <= 2)
          if (timelike && !numberSignal(parts.join(''), chars.slice(Math.max(0, start - CONTEXT_CHARS), start))) continue
          const ok = pass === 'strong'
            ? strong(parts, /\+$/.test(text.slice(Math.max(0, where[start] - 3), where[start]).replace(/[ (]/g, '')))
            : weak(parts, chars.slice(Math.max(0, start - CONTEXT_CHARS), start), joins.map((x) => [...x].filter((c) => !isIgnorable(c)).join('')))
          if (ok) { hit = j; break }
        }
        if (hit) {
          for (let k = i; k < hit; k++) covered[k] = true
          found.push([where[groups[i][0]], ends(groups[hit - 1][1] - 1)])
          i = hit
        } else {
          i++
        }
      }
    }
  }
  return found.sort((a, b) => a[0] - b[0])
}

export function maskChatText(text: string): string {
  let out = ''
  let last = 0
  for (const [start, end] of findSensitive(text)) {
    out += text.slice(last, start) + HIDDEN
    last = end
  }
  return out + text.slice(last)
}
