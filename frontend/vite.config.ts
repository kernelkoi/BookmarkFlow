import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// In development the backend runs on 127.0.0.1:8000; in production it serves the built app itself.
const backend = 'http://127.0.0.1:8000'
const proxyRule = { target: backend, changeOrigin: true }

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': proxyRule,
      '/agent': proxyRule,
    },
  },
})
