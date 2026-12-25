import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const python = { target: process.env.VITE_PYTHON_PROXY_TARGET ?? 'http://127.0.0.1:18082', changeOrigin: true }
const studio = process.env.VITE_STUDIO_PYTHON === '1'
const primary = studio && process.env.VITE_STUDIO_PRIMARY === '1'
const proxy = primary ? { '/api': python } : {
  ...(studio && process.env.VITE_STUDIO_GRAPH_PYTHON !== '0' ? {
    '^/api/graph/v1(?:\\?.*)?$': python,
    '^/api/graph/v1/[0-9a-fA-F-]{36}(?:$|\\?|/(?:concepts|relations|positions|annotations|operations|history)(?:/|\\?|$))': python,
  } : {}),
  ...(studio ? { '/api/studio': python } : {}),
  '/api': {
    target: process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:18081',
    changeOrigin: true,
  },
}

export default defineConfig({
  plugins: [react()],
  base: './',
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
  },
  server: {
    port: 13331,
    strictPort: true,
    host: true,
    proxy,
  },
  preview: {
    port: 13331,
    strictPort: true,
    host: true,
    proxy,
  },
})
