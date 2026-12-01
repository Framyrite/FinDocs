import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiCsrfError, ApiRequestError, request } from "./client";

const config = vi.hoisted(() => ({ API_BASE_URL: "/api" }));
vi.mock("./config", () => config);

const fetchMock = vi.fn<typeof fetch>();

function clearCookies() {
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
}

function response(
  data: unknown,
  status: number,
  headers: HeadersInit = {},
) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function sentOptions(index = 0) {
  const options = fetchMock.mock.calls[index][1];

  if (!options) {
    throw new Error("Параметры запроса не найдены");
  }

  return options;
}

beforeEach(() => {
  config.API_BASE_URL = "/api";
  clearCookies();

  fetchMock
    .mockReset()
    .mockImplementation(async () => new Response(null, { status: 204 }));

  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  clearCookies();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("Cookie-сессия и CSRF в API v1", () => {
  it.each([
    ["POST", "/v1/auth/logout"],
    ["PATCH", "/v1/users/me"],
    ["DELETE", "/v1/auth/sessions/session-1"],
  ])(
    "%s %s отправляет свежий CSRF и сохраняет cookie-сессию",
    async (method, path) => {
      document.cookie = "findocs_csrf=fresh-token; Path=/";

      await request(path, {
        method,
        headers: { "X-CSRF-Token": "stale-token" },
      });

      expect(new Headers(sentOptions().headers).get("X-CSRF-Token")).toBe(
        "fresh-token",
      );

      expect(sentOptions()).toMatchObject({
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
    },
  );

  it.each([
    "/v1/auth/register",
    "/v1/auth/login",
    "/v1/auth/password/set",
  ])(
    "гостевой POST %s не требует и не отправляет CSRF сессии",
    async (path) => {
      await request(path, {
        method: "POST",
        headers: { "X-CSRF-Token": "stale-token" },
      });

      expect(new Headers(sentOptions().headers).has("X-CSRF-Token")).toBe(
        false,
      );

      expect(sentOptions().credentials).toBe("same-origin");
    },
  );

  it("GET не требует CSRF и передаёт AbortSignal", async () => {
    const controller = new AbortController();

    await request("/v1/auth/me", {
      signal: controller.signal,
      headers: { "X-CSRF-Token": "stale-token" },
    });

    expect(new Headers(sentOptions().headers).has("X-CSRF-Token")).toBe(false);
    expect(sentOptions().signal).toBe(controller.signal);
  });

  it("при отсутствии CSRF не отправляет защищённый запрос", async () => {
    await expect(
      request("/v1/auth/logout", { method: "POST" }),
    ).rejects.toBeInstanceOf(ApiCsrfError);

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("при контролируемом повторе после csrf_failed перечитывает cookie", async () => {
    document.cookie = "findocs_csrf=first-token; Path=/";

    fetchMock.mockResolvedValueOnce(
      response(
        {
          error: {
            code: "csrf_failed",
            message: "Проверка сессии не пройдена",
            request_id: "request-1",
          },
        },
        403,
      ),
    );

    await expect(
      request("/v1/auth/logout", { method: "POST" }),
    ).rejects.toMatchObject({ code: "csrf_failed" });

    expect(fetchMock).toHaveBeenCalledTimes(1);

    document.cookie = "findocs_csrf=second-token; Path=/";
    await request("/v1/auth/logout", { method: "POST" });

    expect(new Headers(sentOptions(1).headers).get("X-CSRF-Token")).toBe(
      "second-token",
    );
  });

  it("не отправляет запрос v1 на другой origin", async () => {
    config.API_BASE_URL = "https://another.example/api";
    document.cookie = "findocs_csrf=private-token; Path=/";

    await expect(
      request("/v1/auth/logout", { method: "POST" }),
    ).rejects.toThrow("тот же origin");

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("сохраняет работу старого POST без CSRF до перевода UI на v1", async () => {
    await request("/documents", { method: "POST" });

    expect(fetchMock).toHaveBeenCalledOnce();
  });
});

describe("Подробности ошибок v1", () => {
  it("сохраняет code, details и request_id для ошибки регистрации", async () => {
    fetchMock.mockResolvedValueOnce(
      response(
        {
          error: {
            code: "weak_password",
            message: "Выберите другой пароль",
            details: { reason: "compromised" },
            request_id: "request-1",
          },
        },
        422,
      ),
    );

    await expect(
      request("/v1/auth/register", { method: "POST" }),
    ).rejects.toMatchObject({
      status: 422,
      code: "weak_password",
      serverMessage: "Выберите другой пароль",
      details: { reason: "compromised" },
      requestId: "request-1",
    });
  });

  it("сохраняет Retry-After для 429 и не повторяет POST автоматически", async () => {
    fetchMock.mockResolvedValueOnce(
      response(
        {
          error: {
            code: "too_many_requests",
            message: "Попробуйте позже",
            request_id: "request-2",
          },
        },
        429,
        { "Retry-After": "30" },
      ),
    );

    await expect(
      request("/v1/auth/login", { method: "POST" }),
    ).rejects.toMatchObject({
      status: 429,
      retryAfterSeconds: 30,
    });

    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("читает время ожидания pending из details для 409", async () => {
    document.cookie = "findocs_csrf=csrf-test-token; Path=/";

    fetchMock.mockResolvedValueOnce(
      response(
        {
          error: {
            code: "message_in_progress",
            message: "Ответ готовится",
            details: { retry_after_seconds: 8 },
            request_id: "request-3",
          },
        },
        409,
      ),
    );

    await expect(
      request("/v1/workspaces/ws/chats/chat/messages", { method: "POST" }),
    ).rejects.toMatchObject({
      status: 409,
      code: "message_in_progress",
      retryAfterSeconds: 8,
    });

    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("разбирает Retry-After в формате HTTP-date", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-01T10:00:00Z"));

    fetchMock.mockResolvedValueOnce(
      response({}, 429, {
        "Retry-After": "Tue, 01 Dec 2026 10:00:15 GMT",
      }),
    );

    await expect(request("/v1/auth/me")).rejects.toMatchObject({
      retryAfterSeconds: 15,
    });
  });

  it("при HTML вместо тела ошибки сохраняет HTTP-код и X-Request-ID", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response("<html>Not found</html>", {
        status: 404,
        headers: { "X-Request-ID": "request-header" },
      }),
    );

    const result = request("/v1/auth/me");

    await expect(result).rejects.toBeInstanceOf(ApiRequestError);
    await expect(result).rejects.toMatchObject({
      status: 404,
      requestId: "request-header",
    });
  });
});
