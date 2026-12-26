import { afterEach, beforeEach, expect, it, vi } from "vitest";
import user from "../../../qa/contracts/fixtures/user.json";
import session from "../../../qa/contracts/fixtures/session.json";
import recovery from "../../../qa/contracts/fixtures/recovery_code_response.json";
import { accountApi } from "./account";
import { ApiRequestError, ApiResponseError } from "./errors";
vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const response = (body: unknown, status = 200) =>
  new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  document.cookie = "findocs_csrf=account-csrf; Path=/";
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
});

it("обновляет только имя и проверяет ответ профиля", async () => {
  fetchMock.mockResolvedValue(response(user));
  await expect(
    accountApi.updateMe({
      display_name: "Анна",
      email: "ignored@example.test",
    } as never),
  ).resolves.toEqual(user);
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/users/me",
    expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({ display_name: "Анна" }),
      credentials: "same-origin",
    }),
  );
  const headers = new Headers(fetchMock.mock.calls[0][1]?.headers);
  expect(headers.get("Content-Type")).toBe("application/json");
  expect(headers.get("X-CSRF-Token")).toBe("account-csrf");
});
it("читает до 50 сессий по fixture без кэширования", async () => {
  fetchMock.mockResolvedValue(response({ items: [session] }));
  await expect(accountApi.listSessions()).resolves.toEqual({
    items: [session],
  });
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/auth/sessions",
    expect.objectContaining({ cache: "no-store" }),
  );
});
it.each([
  { items: null },
  { items: [{}] },
  { items: [session, session] },
  { items: [{ ...session, current: "yes" }] },
  { items: [{ ...session, expires_at: "bad" }] },
  { items: [{ ...session, user_agent: 12 }] },
  { items: [session, { ...session, id: "second", current: true }] },
  {
    items: Array.from({ length: 51 }, (_, n) => ({
      ...session,
      id: String(n),
      current: false,
    })),
  },
])("не принимает повреждённый список сессий %#", async (body) => {
  fetchMock.mockResolvedValue(response(body));
  await expect(accountApi.listSessions()).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});
it("отзыв экранирует ID, logout-all не содержит тела", async () => {
  fetchMock.mockResolvedValue(response(null, 204));
  await accountApi.revokeSession("id/?");
  await accountApi.logoutAll();
  expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/sessions/id%2F%3F");
  expect(fetchMock.mock.calls[0][1]?.method).toBe("DELETE");
  expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/logout-all");
  expect(fetchMock.mock.calls[1][1]?.body).toBeUndefined();
});
it("меняет пароль только через JSON без пароля в URL", async () => {
  fetchMock.mockResolvedValue(response(null, 204));
  const data = {
    current_password: "current secret",
    new_password: "new safe password",
  };
  await accountApi.changePassword(data);
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/auth/password/change",
    expect.objectContaining({ method: "POST", body: JSON.stringify(data) }),
  );
});
it("принимает новый код только правильного формата", async () => {
  fetchMock
    .mockResolvedValueOnce(response(recovery))
    .mockResolvedValueOnce(response({ recovery_code: "bad" }));
  await expect(
    accountApi.regenerateRecoveryCode({ password: "current" }),
  ).resolves.toEqual(recovery);
  await expect(
    accountApi.regenerateRecoveryCode({ password: "current" }),
  ).rejects.toBeInstanceOf(ApiResponseError);
});
it("csrf_failed не повторяется автоматически; ручной повтор читает новую cookie", async () => {
  fetchMock
    .mockResolvedValueOnce(
      response(
        {
          error: {
            code: "csrf_failed",
            message: "Ошибка",
            request_id: "trace",
          },
        },
        403,
      ),
    )
    .mockResolvedValueOnce(response(user));
  await expect(
    accountApi.updateMe({ display_name: "Анна" }),
  ).rejects.toBeInstanceOf(ApiRequestError);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  document.cookie = "findocs_csrf=changed; Path=/";
  await accountApi.updateMe({ display_name: "Анна" });
  expect(
    new Headers(fetchMock.mock.calls[1][1]?.headers).get("X-CSRF-Token"),
  ).toBe("changed");
});

it("не считает произвольный JSON 200 успешной сменой пароля вместо 204", async () => {
  fetchMock.mockResolvedValue(response({}));
  await expect(
    accountApi.changePassword({
      current_password: "current",
      new_password: "new safe password",
    }),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it("удаляет аккаунт с паролем и CSRF, принимает только 204", async () => {
  fetchMock
    .mockResolvedValueOnce(response(null, 204))
    .mockResolvedValueOnce(response({}));
  await accountApi.deleteMe("test password");
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/users/me",
    expect.objectContaining({
      method: "DELETE",
      credentials: "same-origin",
      body: JSON.stringify({ password: "test password" }),
    }),
  );
  expect(
    new Headers(fetchMock.mock.calls[0][1]?.headers).get("X-CSRF-Token"),
  ).toBe("account-csrf");
  await expect(accountApi.deleteMe("test password")).rejects.toBeInstanceOf(
    ApiResponseError,
  );
  expect(fetchMock).toHaveBeenCalledTimes(2);
});
