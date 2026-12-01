import { afterEach, expect, it, vi } from "vitest";

const config = vi.hoisted(() => ({
  API_BASE_URL: "/api",
  USE_MOCK: true,
}));

vi.mock("./config", () => config);

afterEach(() => {
  document.cookie = "findocs_csrf=; Path=/; Max-Age=0";
  vi.unstubAllGlobals();
  vi.resetModules();
  config.USE_MOCK = true;
});

it("явный mock проходит через общие проверки клиента без fetch", async () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);

  const { authApi } = await import("./auth");

  await expect(
    authApi.login({
      email: "anna@findocs.example",
      password: "demo-password-for-findocs",
    }),
  ).resolves.toMatchObject({
    user: { email: "anna@findocs.example" },
  });

  await expect(authApi.logout()).resolves.toBeUndefined();

  await expect(authApi.getMe()).rejects.toMatchObject({
    status: 401,
    code: "unauthenticated",
  });

  expect(fetchMock).not.toHaveBeenCalled();
});

it("сбой настоящего API не переключает запрос на mock", async () => {
  config.USE_MOCK = false;

  const fetchMock = vi.fn().mockRejectedValue(new TypeError("Network error"));
  vi.stubGlobal("fetch", fetchMock);

  const { authApi } = await import("./auth");
  const { ApiNetworkError } = await import("./errors");

  await expect(
    authApi.login({
      email: "anna@findocs.example",
      password: "demo-password-for-findocs",
    }),
  ).rejects.toBeInstanceOf(ApiNetworkError);

  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(document.cookie).not.toContain("findocs_csrf");
});
