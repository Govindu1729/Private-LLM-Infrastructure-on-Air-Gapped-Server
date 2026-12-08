import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5174,
    proxy: {
      '/v1': {
        target: 'http://localhost:8012',
        changeOrigin: true,
      },
    },
  },
})
