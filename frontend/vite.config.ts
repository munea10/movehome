import { realpathSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  // Windows에서 드라이브 문자 대소문자(c: / C:)가 섞이면 같은 파일이 두 모듈로 불려 상태가 갈라진다. 실제 경로 표기로 고정한다.
  const root = realpathSync.native(fileURLToPath(new URL('.', import.meta.url)))
  const useMock = loadEnv(mode, root, 'VITE_').VITE_USE_MOCK !== 'false'

  return {
    // public에는 MSW 워커만 둔다. 실제 API 모드에서는 워커 파일도 배포하지 않는다.
    root,
    publicDir: useMock ? 'public' : false,
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: { '@': join(root, 'src') },
    },
  }
})
