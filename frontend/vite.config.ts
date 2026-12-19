import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// In development the backend runs on 127.0.0.1:8000; in production it serves the built app itself.
const backend = 'http://127.0.0.1:8000'
const proxyRule = { target: backend, changeOrigin: true }

export default defineConfig({
  plugins: [vue()],
  resolve: {
    // The package root constructs the full installer even for named service imports.
    // Keep locale and per-component style subpaths untouched.
    alias: [{ find: /^element-plus$/, replacement: 'element-plus/es/components/index.mjs' }],
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('@element-plus/icons-vue')) return 'vendor-icons'
          if (id.includes('element-plus')) return 'vendor-element-plus'
          if (id.includes('vue-router') || id.includes('vue')) return 'vendor-vue'
          if (id.includes('axios')) return 'vendor-http'
          return 'vendor'
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': proxyRule,
      '/agent': proxyRule,
    },
  },
})
