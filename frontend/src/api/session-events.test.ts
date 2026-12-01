import { afterEach, describe, expect, it, vi } from "vitest";
import { request } from "./client";
import { onSessionExpired } from "./session-events";

vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Потеря сессии в API-клиенте", () => {
  it.each(["/v1/auth/me", "/v1/workspaces/workspace-id/documents"])(
    "сообщает о 401 на %s",
    async (path) => {
      const listener = vi.fn();
      const unsubscribe = onSessionExpired(listener);

      try {
        vi.stubGlobal(
          "fetch",
          vi.fn().mockResolvedValue(new Response(null, { status: 401 })),
        );

        await expect(request(path)).rejects.toMatchObject({ status: 401 });

        expect(listener).toHaveBeenCalledTimes(1);
      } finally {
        unsubscribe();
      }
    },
  );

  it.each([401, 403, 429])(
    "гостевой login с HTTP %s не очищает существующую сессию",
    async (status) => {
      const listener = vi.fn();
      const unsubscribe = onSessionExpired(listener);

      try {
        vi.stubGlobal(
          "fetch",
          vi.fn().mockResolvedValue(new Response(null, { status })),
        );

        await expect(
          request("/v1/auth/login", { method: "POST" }),
        ).rejects.toMatchObject({ status });

        expect(listener).not.toHaveBeenCalled();
      } finally {
        unsubscribe();
      }
    },
  );

  it("не очищает новую сессию из-за отменённого старого запроса", async () => {
    const listener = vi.fn();
    const unsubscribe = onSessionExpired(listener);
    const controller = new AbortController();

    try {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async () => {
          controller.abort();
          return new Response(null, { status: 401 });
        }),
      );

      await expect(
        request("/v1/auth/me", { signal: controller.signal }),
      ).rejects.toMatchObject({ status: 401 });

      expect(listener).not.toHaveBeenCalled();
    } finally {
      unsubscribe();
    }
  });
});
