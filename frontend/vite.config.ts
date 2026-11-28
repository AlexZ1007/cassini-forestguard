import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// FORESTGUARD_API overrides the backend the dev server proxies to (default port 8000).
const apiTarget = process.env.FORESTGUARD_API ?? 'http://localhost:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': apiTarget,
    },
  },
})
