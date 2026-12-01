import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import registerFixture from "../../../qa/contracts/fixtures/register_response.json";
import recoveryFixture from "../../../qa/contracts/fixtures/recovery_code_response.json";
import errorFixture from "../../../qa/contracts/fixtures/error_response.json";
import { authApi } from "./auth";
import { ApiRequestError, ApiResponseError } from "./errors";

// Используем реальный клиент и официальные фикстуры Q1, без живого backend.
vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();

const registration = {
  email: "anna@findocs.example",
  display_name: "Анна Смирнова",
  password: "test-password-for-fixture",
};

const login = {
  email: registration.email,
  password: registration.password,
};

const passwordSet = {
  token: "T".repeat(43),
  new_password: "new-test-password-for-fixture",
};

function reply(data: unknown, status = 200, headers: HeadersInit = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function sent() {
  const [url, options] = fetchMock.mock.calls[0];

  if (!options) {
    throw new Error("Параметры запроса не найдены");
  }

  return { url, options };
}

beforeEach(() => {
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
  vi.unstubAllGlobals();
});

describe("Методы авторизации v1", () => {
  it("регистрирует пользователя и возвращает одноразовый код из Q1", async () => {
    fetchMock.mockResolvedValueOnce(reply(registerFixture, 201));

    await expect(authApi.register(registration)).resolves.toEqual(
      registerFixture,
    );

    expect(sent().url).toBe("/api/v1/auth/register");
    expect(sent().options.method).toBe("POST");
    expect(JSON.parse(String(sent().options.body))).toEqual(registration);
    expect(new Headers(sent().options.headers).get("Content-Type")).toBe(
      "application/json",
    );
  });

  it("входит по email и паролю", async () => {
    fetchMock.mockResolvedValueOnce(reply(authFixture));

    await expect(authApi.login(login)).resolves.toEqual(authFixture);

    expect(sent().url).toBe("/api/v1/auth/login");
    expect(JSON.parse(String(sent().options.body))).toEqual(login);
  });

  it("проверяет текущую сессию с возможностью отмены запроса", async () => {
    const controller = new AbortController();
    fetchMock.mockResolvedValueOnce(reply(authFixture));

    await expect(authApi.getMe(controller.signal)).resolves.toEqual(
      authFixture,
    );

    expect(sent().url).toBe("/api/v1/auth/me");
    expect(sent().options.body).toBeUndefined();
    expect(sent().options.signal).toBe(controller.signal);
  });

  it("передаёт токен сброса только в JSON и возвращает новый код", async () => {
    fetchMock.mockResolvedValueOnce(reply(recoveryFixture));

    await expect(authApi.setPasswordWithToken(passwordSet)).resolves.toEqual(
      recoveryFixture,
    );

    expect(sent().url).toBe("/api/v1/auth/password/set");
    expect(JSON.parse(String(sent().options.body))).toEqual(passwordSet);
  });

  it("выходит через защищённый POST с CSRF и принимает 204", async () => {
    document.cookie = "findocs_csrf=csrf-test-token; Path=/";
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

    await expect(authApi.logout()).resolves.toBeUndefined();

    expect(sent().url).toBe("/api/v1/auth/logout");
    expect(sent().options.method).toBe("POST");
    expect(new Headers(sent().options.headers).get("X-CSRF-Token")).toBe(
      "csrf-test-token",
    );
  });
});

describe("Некорректные ответы авторизации", () => {
  it.each([
    {
      name: "user: null",
      body: { ...authFixture, user: null },
      call: () => authApi.getMe(),
    },
    {
      name: "неверный тип email",
      body: {
        ...authFixture,
        user: { ...authFixture.user, email: {} },
      },
      call: () => authApi.login(login),
    },
    {
      name: "нет срока сессии",
      body: { ...authFixture, session_expires_at: undefined },
      call: () => authApi.getMe(),
    },
    {
      name: "csrf_token: null",
      body: { ...authFixture, csrf_token: null },
      call: () => authApi.login(login),
    },
    {
      name: "нет кода после регистрации",
      body: authFixture,
      call: () => authApi.register(registration),
    },
    {
      name: "неверный код после сброса",
      body: { recovery_code: "invalid-code" },
      call: () => authApi.setPasswordWithToken(passwordSet),
    },
  ])("отклоняет $name", async ({ body, call }) => {
    fetchMock.mockResolvedValueOnce(reply(body));

    await expect(call()).rejects.toBeInstanceOf(ApiResponseError);
  });
});

describe("Ошибки сервера не подменяются успешным входом", () => {
  it.each([
    { status: 401, code: "invalid_credentials" },
    { status: 403, code: "registration_closed" },
    { status: 409, code: "email_taken" },
    { status: 429, code: "too_many_requests" },
  ])(
    "сохраняет $status / $code без автоматического повтора",
    async ({ status, code }) => {
      fetchMock.mockResolvedValueOnce(
        reply(
          {
            error: {
              ...errorFixture.error,
              code,
              message: "Действие недоступно",
            },
          },
          status,
          status === 429 ? { "Retry-After": "12" } : {},
        ),
      );

      const result =
        code === "invalid_credentials"
          ? authApi.login(login)
          : authApi.register(registration);

      await expect(result).rejects.toBeInstanceOf(ApiRequestError);
      await expect(result).rejects.toMatchObject({
        status,
        code,
        requestId: errorFixture.error.request_id,
      });

      expect(fetchMock).toHaveBeenCalledOnce();
    },
  );
});
