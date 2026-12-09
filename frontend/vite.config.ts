import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const BACKEND = "http://127.0.0.1:8003";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5174,
    strictPort: true,
    proxy: {
      "/api": {
        target: BACKEND,
        changeOrigin: true,
      },
      "/conversations": { target: BACKEND, changeOrigin: true },
      "/runs": { target: BACKEND, changeOrigin: true },
    },
  },
});
