import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import recoveryFixture from "../../../qa/contracts/fixtures/recovery_code_response.json";
import { authApi } from "../api/auth";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import { notifySessionExpired } from "../api/session-events";
import type { AuthResponse } from "../types/api-v1";
import { createAuthStore } from "./auth-store";

const config = vi.hoisted(() => ({ USE_MOCK: false }));

vi.mock("../api/config", () => config);
vi.mock("../api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    logout: vi.fn(),
    setPasswordWithToken: vi.fn(),
  },
}));

// Каналы доставляют сообщения другим экземплярам, как отдельным вкладкам.
class FakeBroadcastChannel {
  static channels = new Set<FakeBroadcastChannel>();
  static messages: unknown[] = [];

  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;
  closed = false;

  constructor(readonly name: string) {
    FakeBroadcastChannel.channels.add(this);
  }

  postMessage(data: unknown) {
    FakeBroadcastChannel.messages.push(data);

    const peers = [...FakeBroadcastChannel.channels].filter(
      (peer) => peer !== this && peer.name === this.name,
    );

    queueMicrotask(() => {
      for (const peer of peers) {
        if (!peer.closed)
          peer.onmessage?.(new MessageEvent("message", { data }));
      }
    });
  }

  close() {
    this.closed = true;
    this.onmessage = null;
    FakeBroadcastChannel.channels.delete(this);
  }
}

const stops: Array<() => void> = [];
let serverSession: AuthResponse | null;

function session(other = false): AuthResponse {
  return {
    ...authFixture,
    session_expires_at: new Date(Date.now() + 60_000).toISOString(),
    ...(other
      ? {
          user: {
            ...authFixture.user,
            id: "55555555-5555-4555-8555-555555555555",
            email: "other@findocs.example",
          },
          personal_workspace_id: "66666666-6666-4666-8666-666666666666",
        }
      : {}),
  };
}

async function tab() {
  const store = createAuthStore();
  stops.push(store.start());

  await vi.waitFor(() =>
    expect(store.getSnapshot().status).not.toBe("checking"),
  );

  return store;
}

function peer() {
  const channel = new FakeBroadcastChannel("findocs-auth-v1");
  stops.push(() => channel.close());
  return channel;
}

beforeEach(() => {
  vi.resetAllMocks();
  config.USE_MOCK = false;
  FakeBroadcastChannel.channels.clear();
  FakeBroadcastChannel.messages = [];
  vi.stubGlobal("BroadcastChannel", FakeBroadcastChannel);
  serverSession = session();

  vi.mocked(authApi.getMe).mockImplementation(async () => {
    if (!serverSession) throw new ApiRequestError(401, "unauthenticated");
    return serverSession;
  });

  vi.mocked(authApi.login).mockImplementation(async () => {
    serverSession = session(true);
    return serverSession;
  });

  vi.mocked(authApi.register).mockImplementation(async () => {
    serverSession = session(true);
    return { ...serverSession, ...recoveryFixture };
  });

  vi.mocked(authApi.logout).mockImplementation(async () => {
    serverSession = null;
  });

  vi.mocked(authApi.setPasswordWithToken).mockImplementation(async () => {
    serverSession = null;
    return recoveryFixture;
  });
});

afterEach(() => {
  for (const stop of stops.splice(0)) stop();
  vi.unstubAllGlobals();
});

it("выход в одной вкладке очищает состояние другой и отменяет её приватные запросы", async () => {
  const first = await tab();
  const second = await tab();
  const previous = second.getSnapshot();

  await first.logout();

  await vi.waitFor(() => expect(second.getSnapshot().status).toBe("anonymous"));

  expect(second.getSnapshot().session).toBeNull();
  expect(previous.sessionSignal.aborted).toBe(true);
  expect(authApi.getMe).toHaveBeenCalledTimes(3);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("при смене пользователя сразу скрывает прежние данные и принимает ответ backend", async () => {
  const first = await tab();
  const second = await tab();
  const previous = second.getSnapshot();

  let resolve!: (value: AuthResponse) => void;

  vi.mocked(authApi.getMe).mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );

  await first.login({
    email: "other@findocs.example",
    password: "test-password-for-findocs",
  });

  await vi.waitFor(() => expect(second.getSnapshot().status).toBe("checking"));

  expect(second.getSnapshot().session).toBeNull();
  expect(previous.sessionSignal.aborted).toBe(true);

  resolve(session(true));

  await vi.waitFor(() =>
    expect(second.getSnapshot().session?.user.id).toBe(session(true).user.id),
  );

  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("регистрация сообщает другим вкладкам об изменении, не передавая recovery code", async () => {
  serverSession = null;
  const first = await tab();
  const second = await tab();

  const code = await first.register({
    email: "other@findocs.example",
    display_name: "Анна",
    password: "test-password-for-findocs",
  });

  await vi.waitFor(() =>
    expect(second.getSnapshot().status).toBe("authenticated"),
  );

  expect(code).toBe(recoveryFixture.recovery_code);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
  expect(second.getSnapshot().session).not.toHaveProperty("recovery_code");
});

it("сброс пароля синхронизирует завершение сессии, оставляя новый код только вызывающей форме", async () => {
  const first = await tab();
  const second = await tab();

  const code = await first.setPassword({
    token: "T".repeat(43),
    new_password: "new-password-for-findocs",
  });

  await vi.waitFor(() => expect(second.getSnapshot().status).toBe("anonymous"));

  expect(code).toBe(recoveryFixture.recovery_code);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("неудачный выход не рассылает изменение сессии", async () => {
  const first = await tab();
  const second = await tab();
  const previous = second.getSnapshot();

  vi.mocked(authApi.logout).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  await expect(first.logout()).rejects.toBeInstanceOf(ApiNetworkError);

  expect(second.getSnapshot()).toBe(previous);
  expect(FakeBroadcastChannel.messages).toEqual([]);
});

it("сетевая ошибка перепроверки не возвращает данные прежнего пользователя", async () => {
  const first = await tab();
  const second = await tab();

  vi.mocked(authApi.getMe).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  await first.login({
    email: "other@findocs.example",
    password: "test-password-for-findocs",
  });

  await vi.waitFor(() => expect(second.getSnapshot().status).toBe("error"));

  expect(second.getSnapshot().session).toBeNull();

  await second.refreshSession();

  expect(second.getSnapshot().session?.user.id).toBe(session(true).user.id);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("ответ auth/me без сессии не запускает обмен сигналами по кругу", async () => {
  const store = await tab();
  const other = peer();

  vi.mocked(authApi.getMe).mockImplementationOnce(async () => {
    notifySessionExpired();
    throw new ApiRequestError(401, "unauthenticated");
  });

  other.postMessage("session-changed");

  await vi.waitFor(() => expect(store.getSnapshot().status).toBe("anonymous"));

  expect(authApi.getMe).toHaveBeenCalledTimes(2);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("потеря действующей сессии отправляет один сигнал другим вкладкам", async () => {
  const store = await tab();
  const other = peer();
  other.onmessage = vi.fn();

  notifySessionExpired();
  await Promise.resolve();

  expect(store.getSnapshot().status).toBe("anonymous");
  expect(other.onmessage).toHaveBeenCalledTimes(1);
  expect(FakeBroadcastChannel.messages).toEqual(["session-changed"]);
});

it("cleanup закрывает канал; повторный start не создаёт дублирующих слушателей", async () => {
  const store = await tab();
  const old = [...FakeBroadcastChannel.channels][0];

  stops[0]();
  expect(old.closed).toBe(true);

  stops.push(store.start());

  await vi.waitFor(() =>
    expect(store.getSnapshot().status).toBe("authenticated"),
  );

  const other = peer();
  other.postMessage("session-changed");

  await vi.waitFor(() => expect(authApi.getMe).toHaveBeenCalledTimes(3));

  expect(FakeBroadcastChannel.channels.size).toBe(2);
});

it("поздний ответ предыдущей перепроверки не восстанавливает старого пользователя", async () => {
  const store = await tab();
  const other = peer();

  let resolve!: (value: AuthResponse) => void;

  vi.mocked(authApi.getMe).mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );

  other.postMessage("session-changed");

  await vi.waitFor(() => expect(store.getSnapshot().status).toBe("checking"));

  serverSession = session(true);
  other.postMessage("session-changed");

  await vi.waitFor(() =>
    expect(store.getSnapshot().session?.user.id).toBe(session(true).user.id),
  );

  resolve(session());
  await Promise.resolve();
  await Promise.resolve();

  expect(store.getSnapshot().session?.user.id).toBe(session(true).user.id);
});

it("постороннее сообщение не запускает проверку сессии", async () => {
  await tab();
  peer().postMessage({ type: "other-event" });

  await Promise.resolve();

  expect(authApi.getMe).toHaveBeenCalledTimes(1);
});

it("недоступность BroadcastChannel не ломает обычный вход", async () => {
  vi.stubGlobal("BroadcastChannel", undefined);
  const store = await tab();

  await store.login({
    email: "other@findocs.example",
    password: "test-password-for-findocs",
  });

  expect(store.getSnapshot().session?.user.id).toBe(session(true).user.id);
});

it("изолированный frontend mock не подключается к каналу общего сервера", async () => {
  config.USE_MOCK = true;

  await tab();

  expect(FakeBroadcastChannel.channels.size).toBe(0);
});

function pendingResult<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;

  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });

  return { promise, resolve, reject };
}

it.each(["register", "reset"] as const)(
  "откладывает sync во время %s, сохраняет результат и выполняет одну проверку",
  async (kind) => {
    serverSession = kind === "register" ? null : session();

    const store = await tab();
    const previous = store.getSnapshot();
    const other = peer();
    const registration = pendingResult<AuthResponse & typeof recoveryFixture>();
    const reset = pendingResult<typeof recoveryFixture>();

    vi.mocked(authApi.register).mockReturnValueOnce(registration.promise);
    vi.mocked(authApi.setPasswordWithToken).mockReturnValueOnce(reset.promise);

    const result =
      kind === "register"
        ? store.register({
            email: "other@findocs.example",
            display_name: "Анна",
            password: "test-password-for-findocs",
          })
        : store.setPassword({
            token: "T".repeat(43),
            new_password: "new-password-for-findocs",
          });

    const signal =
      kind === "register"
        ? vi.mocked(authApi.register).mock.calls[0][1]
        : vi.mocked(authApi.setPasswordWithToken).mock.calls[0][1];

    other.postMessage("session-changed");
    other.postMessage("session-changed");

    await Promise.resolve();

    expect(signal?.aborted).toBe(false);
    expect(store.getSnapshot()).toMatchObject({
      status: "checking",
      session: null,
      isSubmitting: true,
    });
    expect(previous.sessionSignal.aborted).toBe(true);
    expect(authApi.getMe).toHaveBeenCalledTimes(1);

    serverSession = kind === "register" ? session(true) : null;

    if (kind === "register")
      registration.resolve({ ...session(true), ...recoveryFixture });
    else reset.resolve(recoveryFixture);

    await expect(result).resolves.toBe(recoveryFixture.recovery_code);

    const ownerSignal = store.getIdentitySignal();

    expect(signal?.aborted).toBe(false);

    await vi.waitFor(() => expect(authApi.getMe).toHaveBeenCalledTimes(2));
    await vi.waitFor(() =>
      expect(store.getSnapshot().status).toBe(
        kind === "register" ? "authenticated" : "anonymous",
      ),
    );

    expect(ownerSignal.aborted).toBe(false);
    expect(authApi.register).toHaveBeenCalledTimes(kind === "register" ? 1 : 0);
    expect(authApi.setPasswordWithToken).toHaveBeenCalledTimes(
      kind === "reset" ? 1 : 0,
    );
  },
);

it("перепроверка той же личности отменяет приватные запросы, сохраняя владельца кода", async () => {
  const store = await tab();
  const ownerSignal = store.getIdentitySignal();
  const privateSignal = store.getSnapshot().sessionSignal;
  const pending = pendingResult<AuthResponse>();

  vi.mocked(authApi.getMe).mockReturnValueOnce(pending.promise);

  peer().postMessage("session-changed");

  await Promise.resolve();

  expect(privateSignal.aborted).toBe(true);
  expect(ownerSignal.aborted).toBe(false);
  expect(store.getSnapshot().session).toBeNull();

  pending.resolve({
    ...session(),
    session_expires_at: new Date(Date.now() + 120_000).toISOString(),
  });

  await vi.waitFor(() =>
    expect(store.getSnapshot().status).toBe("authenticated"),
  );

  expect(store.getIdentitySignal()).toBe(ownerSignal);
});

it("ошибка перепроверки не уничтожает владельца кода до подтверждённой смены пользователя", async () => {
  const store = await tab();
  const ownerSignal = store.getIdentitySignal();

  vi.mocked(authApi.getMe).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  peer().postMessage("session-changed");

  await vi.waitFor(() => expect(store.getSnapshot().status).toBe("error"));

  expect(ownerSignal.aborted).toBe(false);
  expect(store.getSnapshot().session).toBeNull();

  serverSession = session(true);

  await store.refreshSession();

  expect(ownerSignal.aborted).toBe(true);
});

it("не теряет отложенную проверку при ошибке регистрации и не повторяет регистрацию", async () => {
  serverSession = null;

  const store = await tab();
  const registration = pendingResult<AuthResponse & typeof recoveryFixture>();

  vi.mocked(authApi.register).mockReturnValueOnce(registration.promise);

  const result = store.register({
    email: "other@findocs.example",
    display_name: "Анна",
    password: "test-password-for-findocs",
  });

  const rejected = expect(result).rejects.toBeInstanceOf(ApiNetworkError);

  peer().postMessage("session-changed");

  await Promise.resolve();

  registration.reject(new ApiNetworkError(new TypeError()));

  await rejected;
  await vi.waitFor(() => expect(authApi.getMe).toHaveBeenCalledTimes(2));

  expect(authApi.register).toHaveBeenCalledTimes(1);
});
