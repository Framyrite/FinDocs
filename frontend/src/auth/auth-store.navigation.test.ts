import { afterEach, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import { authApi } from "../api/auth";
import { ApiRequestError } from "../api/errors";
import { createAuthStore } from "./auth-store";
import type { AuthResponse } from "../types/api-v1";

vi.mock("../api/auth", () => ({
  authApi: { getMe: vi.fn(), login: vi.fn() },
}));

const stops: Array<() => void> = [];

afterEach(() => {
  for (const stop of stops.splice(0)) stop();
  vi.resetAllMocks();
});

function deferred<T>() {
  let resolve!: (value: T) => void;

  const promise = new Promise<T>((done) => {
    resolve = done;
  });

  return { promise, resolve };
}

function response() {
  return {
    ...authFixture,
    session_expires_at: new Date(Date.now() + 60_000).toISOString(),
  };
}

it("уход со страницы отменяет вход, освобождает форму и отклоняет поздний ответ", async () => {
  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );

  const store = createAuthStore();
  stops.push(store.start());
  await Promise.resolve();

  const pending = deferred<AuthResponse>();
  vi.mocked(authApi.login).mockReturnValue(pending.promise);

  const result = store.login({
    email: authFixture.user.email,
    password: "demo-password-for-findocs",
  });

  const rejected = expect(result).rejects.toMatchObject({ name: "AbortError" });
  const signal = vi.mocked(authApi.login).mock.calls[0][1];

  store.cancelPendingAction();

  expect(signal?.aborted).toBe(true);
  expect(store.getSnapshot().isSubmitting).toBe(false);

  pending.resolve(response());
  await rejected;

  expect(store.getSnapshot().status).toBe("anonymous");
});

it("cleanup страницы не отменяет первоначальную проверку сессии", async () => {
  const pending = deferred<AuthResponse>();
  vi.mocked(authApi.getMe).mockReturnValue(pending.promise);

  const store = createAuthStore();
  stops.push(store.start());

  const signal = vi.mocked(authApi.getMe).mock.calls[0][0];

  store.cancelPendingAction();
  expect(signal?.aborted).toBe(false);

  pending.resolve(response());
  await Promise.resolve();

  expect(store.getSnapshot().status).toBe("authenticated");
});
