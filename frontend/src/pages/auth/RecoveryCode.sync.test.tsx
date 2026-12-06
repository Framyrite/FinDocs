import { StrictMode } from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import registerFixture from "../../../../qa/contracts/fixtures/register_response.json";
import recoveryFixture from "../../../../qa/contracts/fixtures/recovery_code_response.json";
import { authApi } from "../../api/auth";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { AuthProvider } from "../../auth/AuthProvider";
import type {
  AuthResponse,
  RegisterResponse,
  RecoveryCodeResponse,
} from "../../types/api-v1";
import { AuthPage } from "./AuthPage";
import { SetPasswordPage } from "./SetPasswordPage";

const sync = vi.hoisted(() => ({
  notify: null as (() => void) | null,
}));

vi.mock("../../api/config", () => ({ USE_MOCK: false }));

vi.mock("../../auth/session-sync", () => ({
  connectSessionSync: (notify: () => void) => {
    sync.notify = notify;

    return {
      publish: vi.fn(),
      close: () => {
        sync.notify = null;
      },
    };
  },
}));

vi.mock("../../api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
    register: vi.fn(),
    setPasswordWithToken: vi.fn(),
  },
}));

function pendingResult<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;

  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });

  return { promise, resolve, reject };
}

function unloadPrevented() {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

function mount(kind: "register" | "reset" = "register") {
  window.history.replaceState(
    null,
    "",
    kind === "reset" ? `/set-password#token=${"T".repeat(43)}` : "/register",
  );

  return render(
    <StrictMode>
      <MemoryRouter
        initialEntries={[kind === "reset" ? "/set-password" : "/register"]}
      >
        <AuthProvider>
          <Routes>
            <Route path="/register" element={<AuthPage mode="register" />} />
            <Route path="/set-password" element={<SetPasswordPage />} />
            <Route path="/login" element={<h1>Страница входа</h1>} />
            <Route
              path="/w/:workspaceId/library"
              element={<h1>Личная библиотека</h1>}
            />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </StrictMode>,
  );
}

async function registerAccount() {
  await screen.findByRole("heading", { name: "Создайте аккаунт" });

  await userEvent.type(screen.getByLabelText("Имя", { exact: true }), "Анна");
  await userEvent.type(screen.getByLabelText("Почта"), authFixture.user.email);
  await userEvent.type(
    screen.getByLabelText("Пароль", { exact: true }),
    "test-password-for-findocs",
  );

  await userEvent.click(
    screen.getByRole("button", { name: "Зарегистрироваться" }),
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  sync.notify = null;

  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
  vi.mocked(authApi.register).mockResolvedValue(registerFixture);
  vi.mocked(authApi.setPasswordWithToken).mockResolvedValue(recoveryFixture);
});

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

it.each(["register", "reset"] as const)(
  "session-changed во время %s не отменяет запрос и не теряет одноразовый код",
  async (kind) => {
    const registration = pendingResult<RegisterResponse>();
    const reset = pendingResult<RecoveryCodeResponse>();

    vi.mocked(authApi.register).mockReturnValueOnce(registration.promise);
    vi.mocked(authApi.setPasswordWithToken).mockReturnValueOnce(reset.promise);

    mount(kind);
    await act(async () => {});

    if (kind === "register") {
      await registerAccount();
    } else {
      await userEvent.type(
        screen.getByLabelText("Новый пароль", { exact: true }),
        "new-password-for-findocs",
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Сохранить пароль" }),
      );
    }

    const signal =
      kind === "register"
        ? vi.mocked(authApi.register).mock.calls[0][1]
        : vi.mocked(authApi.setPasswordWithToken).mock.calls[0][1];

    const checksBefore = vi.mocked(authApi.getMe).mock.calls.length;
    const check = pendingResult<AuthResponse>();

    vi.mocked(authApi.getMe).mockReturnValueOnce(check.promise);

    act(() => {
      sync.notify?.();
      sync.notify?.();
    });

    expect(signal?.aborted).toBe(false);
    expect(authApi.getMe).toHaveBeenCalledTimes(checksBefore);

    await act(async () => {
      if (kind === "register") registration.resolve(registerFixture);
      else reset.resolve(recoveryFixture);
    });

    await waitFor(() =>
      expect(authApi.getMe).toHaveBeenCalledTimes(checksBefore + 1),
    );

    expect(
      screen.queryByLabelText("Код восстановления"),
    ).not.toBeInTheDocument();
    expect(unloadPrevented()).toBe(true);

    await act(async () => {
      if (kind === "register") check.resolve(authFixture);
      else check.reject(new ApiRequestError(401, "unauthenticated"));
    });

    const code =
      kind === "register"
        ? registerFixture.recovery_code
        : recoveryFixture.recovery_code;

    expect(await screen.findByText(code)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();
    expect(signal?.aborted).toBe(false);
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  },
);

it.each([false, true])(
  "подтверждение той же личности сохраняет код и состояние галочки saved=%s",
  async (saved) => {
    mount();
    await registerAccount();
    await screen.findByText(registerFixture.recovery_code);

    if (saved) {
      await userEvent.click(
        screen.getByLabelText("Код восстановления сохранён"),
      );
    }

    const check = pendingResult<AuthResponse>();

    vi.mocked(authApi.getMe).mockReturnValueOnce(check.promise);

    act(() => sync.notify?.());

    expect(
      screen.queryByText(registerFixture.recovery_code),
    ).not.toBeInTheDocument();
    expect(unloadPrevented()).toBe(!saved);

    await act(async () =>
      check.resolve({
        ...authFixture,
        session_expires_at: "2027-01-01T10:00:00Z",
      }),
    );

    expect(
      await screen.findByText(registerFixture.recovery_code),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Код восстановления сохранён")).toHaveProperty(
      "checked",
      saved,
    );
  },
);

it("после сетевого сбоя повторная проверка той же личности возвращает несохранённый код", async () => {
  mount();
  await registerAccount();
  await screen.findByText(registerFixture.recovery_code);

  vi.mocked(authApi.getMe).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  act(() => sync.notify?.());

  await screen.findByRole("heading", { name: "Не удалось проверить сессию" });

  expect(
    screen.queryByText(registerFixture.recovery_code),
  ).not.toBeInTheDocument();
  expect(unloadPrevented()).toBe(true);

  vi.mocked(authApi.getMe).mockResolvedValueOnce(authFixture);

  await userEvent.click(screen.getByRole("button", { name: "Повторить" }));

  expect(
    await screen.findByText(registerFixture.recovery_code),
  ).toBeInTheDocument();
});

it("подтверждённая смена пользователя удаляет код регистрации", async () => {
  mount();
  await registerAccount();
  await screen.findByText(registerFixture.recovery_code);

  vi.mocked(authApi.getMe).mockResolvedValueOnce({
    ...authFixture,
    user: {
      ...authFixture.user,
      id: "55555555-5555-4555-8555-555555555555",
    },
    personal_workspace_id: "66666666-6666-4666-8666-666666666666",
  });

  act(() => sync.notify?.());

  await screen.findByRole("heading", { name: "Личная библиотека" });

  expect(
    screen.queryByText(registerFixture.recovery_code),
  ).not.toBeInTheDocument();
  expect(unloadPrevented()).toBe(false);
});

it("новый вход в другой вкладке удаляет код после сброса пароля", async () => {
  mount("reset");
  await act(async () => {});

  await userEvent.type(
    screen.getByLabelText("Новый пароль", { exact: true }),
    "new-password-for-findocs",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  );

  await screen.findByText(recoveryFixture.recovery_code);

  vi.mocked(authApi.getMe).mockResolvedValueOnce(authFixture);

  act(() => sync.notify?.());

  await screen.findByRole("heading", { name: "Ссылка недействительна" });

  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  expect(unloadPrevented()).toBe(false);
});
