import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import registerFixture from "../../../qa/contracts/fixtures/register_response.json";
import { authApi } from "../api/auth";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import { notifySessionExpired } from "../api/session-events";
import { createAuthStore } from "./auth-store";
import type { AuthResponse } from "../types/api-v1";

vi.mock("../api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    logout: vi.fn(),
    setPasswordWithToken: vi.fn(),
  },
}));

const credentials = {
  email: authFixture.user.email,
  password: "demo-password-for-findocs",
};

const stops: Array<() => void> = [];

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-01T10:00:00Z"));

  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
});

afterEach(() => {
  for (const stop of stops.splice(0)) stop();
  vi.useRealTimers();
});

async function startStore() {
  const store = createAuthStore();
  stops.push(store.start());

  await Promise.resolve();
  await Promise.resolve();

  return store;
}

// Управляем порядком ответов, чтобы воспроизвести запоздавшие запросы.
function deferred<T>() {
  let resolve!: (value: T) => void;

  const promise = new Promise<T>((done) => {
    resolve = done;
  });

  return { promise, resolve };
}

describe("Состояние авторизации", () => {
  it("проверяет сессию и сохраняет только разрешённые поля", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(registerFixture);

    const store = await startStore();
    const state = store.getSnapshot();

    expect(state.status).toBe("authenticated");
    expect(state.session?.personal_workspace_id).toBe(
      authFixture.personal_workspace_id,
    );
    expect(state.session).not.toHaveProperty("recovery_code");
    expect(state.session).not.toHaveProperty("csrf_token");
  });

  it("при 401 становится анонимным, при сетевой ошибке предлагает повторную проверку", async () => {
    const store = await startStore();

    expect(store.getSnapshot().status).toBe("anonymous");

    vi.mocked(authApi.getMe).mockRejectedValueOnce(
      new ApiNetworkError(new TypeError()),
    );

    await store.refreshSession();

    expect(store.getSnapshot()).toMatchObject({
      status: "error",
      session: null,
    });
    expect(store.getSnapshot().error).toBeTruthy();

    vi.mocked(authApi.getMe).mockResolvedValueOnce(authFixture);
    await store.refreshSession();

    expect(store.getSnapshot().status).toBe("authenticated");
  });

  it("возвращает код регистрации вызывающей форме, не сохраняя его в сессии", async () => {
    const store = await startStore();

    vi.mocked(authApi.register).mockResolvedValue(registerFixture);

    const code = await store.register({
      ...credentials,
      display_name: "Анна",
    });

    expect(code).toBe(registerFixture.recovery_code);
    expect(store.getSnapshot().session).not.toHaveProperty("recovery_code");
    expect(store.getSnapshot().isSubmitting).toBe(false);
  });

  it("при выходе отменяет приватные запросы и меняет ключ приватного экрана", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
    vi.mocked(authApi.logout).mockResolvedValue();

    const store = await startStore();
    const previous = store.getSnapshot();

    await store.logout();

    expect(previous.sessionSignal.aborted).toBe(true);
    expect(store.getSnapshot()).toMatchObject({
      status: "anonymous",
      session: null,
      isSubmitting: false,
    });
    expect(store.getSnapshot().sessionVersion).toBeGreaterThan(
      previous.sessionVersion,
    );
  });

  it("при сбое выхода сохраняет сессию и возвращает ошибку форме", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(authFixture);

    const store = await startStore();
    const error = new ApiNetworkError(new TypeError());

    vi.mocked(authApi.logout).mockRejectedValue(error);

    await expect(store.logout()).rejects.toBe(error);

    expect(store.getSnapshot().status).toBe("authenticated");
    expect(store.getSnapshot().isSubmitting).toBe(false);
  });

  it("401 защищённого запроса очищает сессию; поздний вход её не восстанавливает", async () => {
    const store = await startStore();
    const pending = deferred<AuthResponse>();

    vi.mocked(authApi.login).mockReturnValue(pending.promise);

    const result = store.login(credentials);
    const rejected = expect(result).rejects.toMatchObject({
      name: "AbortError",
    });

    const signal = vi.mocked(authApi.login).mock.calls[0][1];

    notifySessionExpired();

    expect(signal?.aborted).toBe(true);

    pending.resolve(authFixture);
    await rejected;

    expect(store.getSnapshot().status).toBe("anonymous");
  });

  it("смена пользователя отменяет запросы предыдущей сессии", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(authFixture);

    const store = await startStore();
    const previous = store.getSnapshot();

    vi.mocked(authApi.login).mockResolvedValue({
      ...authFixture,
      user: { ...authFixture.user, id: "another-user" },
      personal_workspace_id: "another-workspace",
    });

    await store.login(credentials);

    expect(previous.sessionSignal.aborted).toBe(true);
    expect(store.getSnapshot().session?.user.id).toBe("another-user");
  });

  it("сброс пароля возвращает новый код и оставляет пользователя без сессии", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(authFixture);

    const store = await startStore();

    vi.mocked(authApi.setPasswordWithToken).mockResolvedValue({
      recovery_code: registerFixture.recovery_code,
    });

    await expect(
      store.setPassword({
        token: "demo-token",
        new_password: credentials.password,
      }),
    ).resolves.toBe(registerFixture.recovery_code);

    expect(store.getSnapshot()).toMatchObject({
      status: "anonymous",
      session: null,
      isSubmitting: false,
    });
  });

  it("не отправляет повторный вход, пока первый не завершён", async () => {
    const store = await startStore();
    const pending = deferred<AuthResponse>();

    vi.mocked(authApi.login).mockReturnValue(pending.promise);

    const result = store.login(credentials);

    await expect(store.login(credentials)).rejects.toThrow("Дождитесь");
    expect(authApi.login).toHaveBeenCalledTimes(1);

    pending.resolve(authFixture);
    await result;
  });

  it("не завершает сессию по первоначальному сроку и не опрашивает auth/me в фоне", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue({
      ...authFixture,
      session_expires_at: new Date(Date.now() + 1000).toISOString(),
    });

    const store = await startStore();
    const previous = store.getSnapshot();

    await vi.advanceTimersByTimeAsync(13 * 60 * 60 * 1000);

    expect(store.getSnapshot()).toBe(previous);
    expect(store.getSnapshot().status).toBe("authenticated");
    expect(previous.sessionSignal.aborted).toBe(false);
    expect(authApi.getMe).toHaveBeenCalledTimes(1);
  });

  it("доверяет успешной проверке backend при расхождении часов браузера", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue({
      ...authFixture,
      session_expires_at: new Date(Date.now() - 60_000).toISOString(),
    });

    const store = await startStore();

    expect(store.getSnapshot().status).toBe("authenticated");
    expect(store.getSnapshot().sessionSignal.aborted).toBe(false);
  });

  it("после cleanup не принимает старый ответ и допускает повторный запуск", async () => {
    const old = deferred<AuthResponse>();

    vi.mocked(authApi.getMe).mockReturnValueOnce(old.promise);

    const store = createAuthStore();
    const stop = store.start();
    const signal = vi.mocked(authApi.getMe).mock.calls[0][0];

    stop();
    stops.push(store.start());

    old.resolve(authFixture);

    await Promise.resolve();
    await Promise.resolve();

    expect(signal?.aborted).toBe(true);
    expect(store.getSnapshot().status).toBe("anonymous");
  });

  it("при 403 от auth/me возвращается к входу и принимает новую сессию", async () => {
    vi.mocked(authApi.getMe).mockRejectedValue(
      new ApiRequestError(403, "CSRF cookie invalid"),
    );

    const store = await startStore();

    expect(store.getSnapshot()).toMatchObject({
      status: "anonymous",
      session: null,
      error: null,
      isSubmitting: false,
    });

    vi.mocked(authApi.login).mockResolvedValue(authFixture);
    await store.login(credentials);

    expect(store.getSnapshot().status).toBe("authenticated");
  });
});
