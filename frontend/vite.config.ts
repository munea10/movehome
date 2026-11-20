import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  const root = fileURLToPath(new URL('.', import.meta.url))
  const useMock = loadEnv(mode, root, 'VITE_').VITE_USE_MOCK !== 'false'

  return {
    // public에는 MSW 워커만 둔다. 실제 API 모드에서는 워커 파일도 배포하지 않는다.
    publicDir: useMock ? 'public' : false,
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
    },
  }
})
