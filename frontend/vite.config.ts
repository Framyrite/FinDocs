/// <reference types="vitest" />
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],

  server: {
    proxy: {
      // Контракт Alpha: сохраняем полный путь /api/v1/… .
      // Запись стоит первой, до общего правила для старого API.
      "/api/v1": {
        target: "http://127.0.0.1:8000",
        changeOrigin: false,
      },

      // Старые маршруты MVP 1 используют удаление префикса /api.
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },

  test: {
    globals: true,
    environment: "jsdom",
    setupFiles: "./src/test/setup.ts",
  },
});
