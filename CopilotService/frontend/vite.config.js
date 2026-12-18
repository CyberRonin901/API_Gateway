import process from 'node:process'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')

  const rawPort = env.FRONTEND_PORT?.trim()
  const port = Number(rawPort)
  if (!rawPort || !Number.isInteger(port) || port <= 0 || port > 65535) {
    throw new Error('Missing or invalid required environment variable: FRONTEND_PORT')
  }

  const backendBaseUrl = env.VITE_API_BASE_URL?.trim().replace(/\/+$/, '')
  if (!backendBaseUrl) {
    throw new Error('Missing required environment variable: VITE_API_BASE_URL')
  }

  const proxy = {
    '/api': {
      target: backendBaseUrl,
      changeOrigin: true,
    },
    '/health': {
      target: backendBaseUrl,
      changeOrigin: true,
    },
  }

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port,
      strictPort: true,
      proxy,
    },
    preview: {
      port,
      strictPort: true,
      proxy,
    },
  }
})
