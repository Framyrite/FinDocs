import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import errorFixture from "../../../qa/contracts/fixtures/error_response.json";
import { createAuthStore } from "../auth/auth-store";
import { ApiRequestError, request } from "./client";
import { onSessionExpired } from "./session-events";

// Используем настоящий клиент и auth-store. Подменяем только HTTP-ответы.
vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));

const fetchMock = vi.fn<typeof fetch>();
const cleanups: Array<() => void> = [];

const passwordOperations = [
  "/v1/auth/password/change",
  "/v1/auth/recovery-code",
];

function errorResponse(code: string | undefined, status = 401) {
  return new Response(
    code === undefined
      ? null
      : JSON.stringify({
          error: {
            ...errorFixture.error,
            code,
            message: "Ошибка запроса.",
          },
        }),
    {
      status,
      headers: { "Content-Type": "application/json" },
    },
  );
}

beforeEach(() => {
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup();
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
  vi.unstubAllGlobals();
});

function listen() {
  const listener = vi.fn();
  cleanups.push(onSessionExpired(listener));
  return listener;
}

async function authenticatedStore() {
  fetchMock.mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        ...authFixture,
        session_expires_at: new Date(Date.now() + 60_000).toISOString(),
      }),
      { headers: { "Content-Type": "application/json" } },
    ),
  );

  const store = createAuthStore();
  cleanups.push(store.start());

  await vi.waitFor(() => {
    expect(store.getSnapshot().status).toBe("authenticated");
  });

  fetchMock.mockClear();
  document.cookie = "findocs_csrf=test-csrf-token; Path=/";

  return store;
}

describe("401 от операций с текущим паролем", () => {
  it.each(passwordOperations)(
    "invalid_credentials от %s сохраняет сессию и приватные запросы",
    async (path) => {
      const store = await authenticatedStore();
      const previous = store.getSnapshot();
      const listener = listen();

      fetchMock.mockResolvedValueOnce(errorResponse("invalid_credentials"));

      const result = request(path, {
        method: "POST",
        signal: previous.sessionSignal,
      });

      await expect(result).rejects.toBeInstanceOf(ApiRequestError);
      await expect(result).rejects.toMatchObject({
        status: 401,
        code: "invalid_credentials",
      });

      expect(listener).not.toHaveBeenCalled();
      expect(store.getSnapshot()).toBe(previous);
      expect(previous.sessionSignal.aborted).toBe(false);
      expect(fetchMock).toHaveBeenCalledOnce();
    },
  );

  it.each(
    passwordOperations.flatMap((path) =>
      ["unauthenticated", "session_expired"].map((code) => ({
        path,
        code,
      })),
    ),
  )(
    "$code от $path очищает сессию и отменяет приватные запросы",
    async ({ path, code }) => {
      const store = await authenticatedStore();
      const previous = store.getSnapshot();
      const listener = listen();

      fetchMock.mockResolvedValueOnce(errorResponse(code));

      await expect(
        request(path, {
          method: "POST",
          signal: previous.sessionSignal,
        }),
      ).rejects.toMatchObject({
        status: 401,
        code,
      });

      expect(listener).toHaveBeenCalledTimes(1);
      expect(store.getSnapshot()).toMatchObject({
        status: "anonymous",
        session: null,
      });
      expect(previous.sessionSignal.aborted).toBe(true);
      expect(fetchMock).toHaveBeenCalledOnce();
    },
  );
});

describe("Потеря сессии в API-клиенте", () => {
  it.each(
    ["/v1/auth/me", "/v1/workspaces/workspace-id/documents"].flatMap((path) =>
      ["unauthenticated", "session_expired"].map((code) => ({
        path,
        code,
      })),
    ),
  )("сообщает о $code на $path", async ({ path, code }) => {
    const listener = listen();
    fetchMock.mockResolvedValueOnce(errorResponse(code));

    await expect(request(path)).rejects.toMatchObject({
      status: 401,
      code,
    });

    expect(listener).toHaveBeenCalledTimes(1);
  });

  it.each([
    { status: 401, code: "invalid_credentials" },
    { status: 403, code: "origin_not_allowed" },
    { status: 429, code: "too_many_requests" },
  ])(
    "гостевой login с HTTP $status не очищает существующую сессию",
    async ({ status, code }) => {
      const listener = listen();
      fetchMock.mockResolvedValueOnce(errorResponse(code, status));

      await expect(
        request("/v1/auth/login", { method: "POST" }),
      ).rejects.toMatchObject({
        status,
        code,
      });

      expect(listener).not.toHaveBeenCalled();
    },
  );

  it("не очищает новую сессию из-за отменённого старого запроса", async () => {
    const listener = listen();
    const controller = new AbortController();

    fetchMock.mockImplementationOnce(async () => {
      controller.abort();
      return errorResponse("session_expired");
    });

    await expect(
      request("/v1/auth/me", { signal: controller.signal }),
    ).rejects.toMatchObject({ status: 401 });

    expect(listener).not.toHaveBeenCalled();
  });

  it.each([undefined, "unexpected_401"])(
    "401 с неподтверждённым кодом %s возвращает ошибку без события потери сессии",
    async (code) => {
      const listener = listen();
      fetchMock.mockResolvedValueOnce(errorResponse(code));

      await expect(
        request("/v1/workspaces/workspace-id/documents"),
      ).rejects.toMatchObject({ status: 401 });

      expect(listener).not.toHaveBeenCalled();
    },
  );
});
