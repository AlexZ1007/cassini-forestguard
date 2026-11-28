import react from '@vitejs/plugin-react'
import { defineConfig, defaultClientConditions } from 'vite'

// FORESTGUARD_API overrides the backend the dev server proxies to (default port 8000).
const apiTarget = process.env.FORESTGUARD_API ?? 'http://localhost:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  resolve: {
    // deck.gl ships a WebGL-only build without its WebGPU code paths; we only use WebGL.
    conditions: ['visgl:webgl-only', ...defaultClientConditions],
  },
  server: {
    port: 5173,
    proxy: {
      '/api': apiTarget,
    },
  },
})
