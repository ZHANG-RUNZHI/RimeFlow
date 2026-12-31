import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { resolve } from "path";

export default defineConfig({
  plugins: [vue()],
  base: "/",
  build: {
    outDir: resolve(__dirname, "../web/dist"),
    emptyOutDir: true,
    chunkSizeWarningLimit: 1800,
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:18928",
      "/fonts": "http://127.0.0.1:18928",
    },
  },
});
