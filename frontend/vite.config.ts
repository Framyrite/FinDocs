/// <reference types="vitest" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  // Эти переменные читает только конфигурация Vite, не код браузера.
  const env = loadEnv(mode, process.cwd(), "");
  const certPath = env.FINDOCS_DEV_HTTPS_CERT?.trim();
  const keyPath = env.FINDOCS_DEV_HTTPS_KEY?.trim();

  if (Boolean(certPath) !== Boolean(keyPath)) {
    throw new Error(
      "Для HTTPS укажите и FINDOCS_DEV_HTTPS_CERT, и FINDOCS_DEV_HTTPS_KEY.",
    );
  }

  return {
    plugins: [react()],

    server: {
      host: "127.0.0.1",
      port: 5173,

      // Origin указан в настройках backend: автоматически менять порт нельзя.
      strictPort: true,

      https:
        certPath && keyPath
          ? {
              cert: readFileSync(resolve(certPath)),
              key: readFileSync(resolve(keyPath)),
            }
          : undefined,

      proxy: {
        "/api": {
          target: "http://127.0.0.1:8000",
          changeOrigin: false,

          // Backend доверяет локальному proxy и видит исходную схему HTTPS.
          // Полный путь /api/... сохраняется.
          xfwd: true,
        },
      },
    },

    test: {
      globals: true,
      environment: "jsdom",
      setupFiles: "./src/test/setup.ts",
      // Ограничиваем число одновременных jsdom-процессов под нагрузкой.
      maxWorkers: 2,
    },
  };
});
