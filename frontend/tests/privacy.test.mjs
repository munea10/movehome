// 화면 쪽 번호 가리기(서버 app/privacy.py와 같은 결과인지). 실행: npm test
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { after, before, test } from 'node:test'
import { mkdtempSync, realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'vite'

// Windows에서 작업 폴더의 드라이브 문자 대소문자(c: / C:)가 다르면 Vite가 같은 파일을 두 모듈로 불러 탭 상태가 갈라진다.
// (Git Bash에서 세션 테스트 13~16건이 실패한 원인.) 실제 경로 표기로 고정한다.
const ROOT = realpathSync.native(process.cwd())

let vite
let mask
before(async () => {
  vite = await createServer({ root: ROOT, cacheDir: mkdtempSync(join(tmpdir(), 'movehome-vite-')), server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } })
  mask = (await vite.ssrLoadModule('/src/lib/chat-privacy.ts')).maskChatText
})
after(async () => { await vite?.close() })

const CASES = [
  '010⎯0000⎯0000', '제 번호는 010          0000          0000 입니다', '010⁠0000⁠0000', '0​1​0​0​0​0​0​0​0​0​0',
  '010-0000-0000일 경우 연락 주세요', '０１０－１２３４－５６７８', '٠١٠-١٢٣٤-٥٦٧٨', '𝟎𝟏𝟎-𝟏𝟐𝟑𝟒-𝟓𝟔𝟕𝟖', '⓪①⓪-①②③④-⑤⑥⑦⑧', '주민 900101 ⎯ 1234567',
  '계좌 110⁠123⁠456789', '카드 4111 1111 1111 1111', '+82 10 1234 5678', '(051) 777 - 8888', '1588 ⎯ 1234', '전화 0\n1\n0\n1\n2\n3\n4\n5\n6\n7\n8',
  '2026-11-26까지 14일 이내에 신고합니다.', '100,000원 이하의 과태료', '「주민등록법」 제16조제1항', '2026. 3. 3. ~ 2026. 11. 30.', '5ℓ: 220 | 10ℓ: 430',
  '19:00~22:00', '20260201~20261215', '1인당 220 | 430 | 650 | 1000', '2026-11-26 010-1234-5678', '매주 수요일 18:00 ~ 20:00', '010:1234:5678',
  '110-123-456789로 보내주세요', '계​좌 12345678 입니다', '010ㅡ1234ㅡ5678',
  '신청 기간: 2026.01.02~2026.12.31', '2025.01.02~2025.03.31 문의 010-1234-5678', '2026.12.31 계좌 110-123-456789',
  '전화번호 010:12:34:0000', '010:12:34:0000', '입금액은 100,000,000원입니다', '보증금 100,000,000원을 송금', '운영 09:00~18:00, 문의 시간 13:30',
]

test('서버와 같은 결과를 낸다(합성 번호)', () => {
  const script = 'import json,sys\nsys.path.insert(0,"../backend")\nfrom app.privacy import mask_sensitive\nprint(json.dumps([mask_sensitive(t) for t in json.load(sys.stdin)], ensure_ascii=False))'
  const python = process.platform === 'win32' ? '../backend/.venv/Scripts/python.exe' : '../backend/.venv/bin/python'
  let server
  try {
    server = JSON.parse(execFileSync(python, ['-c', script], { input: JSON.stringify(CASES), encoding: 'utf8', env: { ...process.env, PYTHONUTF8: '1' } }))
  } catch {
    test.skip?.('백엔드 가상환경 없음')
    return
  }
  CASES.forEach((text, i) => assert.equal(mask(text), server[i], text))
})

test('Codex 2차 변형과 정상 숫자', () => {
  assert.ok(mask('010⎯0000⎯0000').includes('[번호 숨김]'))
  assert.equal(mask('2026-11-26까지 14일, 100,000원'), '2026-11-26까지 14일, 100,000원')
  assert.ok(!mask('010-1234-5678일 경우').includes('5678'))
})
