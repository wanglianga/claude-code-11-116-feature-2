import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// dev 下把 /api 代理到本地 FastAPI；生产由 nginx 同源反代
export default defineConfig({
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.VITE_API_TARGET || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
  },
});
