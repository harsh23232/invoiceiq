import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// The browser calls the API on the same origin (/api); in development Vite proxies it to FastAPI.
// VITE_API_BASE_URL can point the built app at another origin instead.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'
  return {
    plugins: [react(), tailwindcss()],
    resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
    server: { port: 5173, proxy: { '/api': { target, changeOrigin: false } } },
    preview: { port: 4173, proxy: { '/api': { target, changeOrigin: false } } },
    build: { chunkSizeWarningLimit: 1200 },
  }
})
