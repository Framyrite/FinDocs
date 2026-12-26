import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  createMemoryRouter,
  RouterProvider,
  useLocation,
} from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import sessionFixture from "../../../../qa/contracts/fixtures/session.json";
import recoveryFixture from "../../../../qa/contracts/fixtures/recovery_code_response.json";
import type { AuthResponse, RecoveryCodeResponse } from "../../types/api-v1";
import { authApi } from "../../api/auth";
import { accountApi } from "../../api/account";
import { ApiRequestError } from "../../api/errors";
import { notifySessionExpired } from "../../api/session-events";
import { AuthProvider } from "../../auth/AuthProvider";
import { AppRoutes } from "../../AppRoutes";
const sync = vi.hoisted(() => ({
  peer: undefined as (() => void) | undefined,
  publish: vi.fn(),
}));
vi.mock("../../auth/session-sync", () => ({
  connectSessionSync: (callback: () => void) => {
    sync.peer = callback;
    return { publish: sync.publish, close: vi.fn() };
  },
}));
vi.mock("../../api/config", () => ({ USE_MOCK: false, API_BASE_URL: "/api" }));
vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), logout: vi.fn(), login: vi.fn() },
}));
vi.mock("../../api/account", () => ({
  accountApi: {
    updateMe: vi.fn(),
    listSessions: vi.fn(),
    changePassword: vi.fn(),
    regenerateRecoveryCode: vi.fn(),
    revokeSession: vi.fn(),
    logoutAll: vi.fn(),
    deleteMe: vi.fn(),
  },
}));
const password = "A safe new password 2026";
const otherSession = {
  ...sessionFixture,
  id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
  current: false,
  user_agent: "Other browser",
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function Location() {
  return <output data-testid="path">{useLocation().pathname}</output>;
}
function mount(initialEntries = ["/account"]) {
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <>
            <AppRoutes />
            <Location />
          </>
        ),
      },
    ],
    { initialEntries },
  );
  return {
    ...render(
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>,
    ),
    router,
  };
}
async function loaded() {
  await screen.findByRole("heading", { name: "Аккаунт", exact: true });
  await screen.findByText("Текущая сессия");
}
beforeEach(() => {
  vi.resetAllMocks();
  sync.peer = undefined;
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
  vi.mocked(authApi.logout).mockResolvedValue();
  vi.mocked(accountApi.listSessions).mockResolvedValue({
    items: [sessionFixture, otherSession],
  });
  vi.mocked(accountApi.updateMe).mockResolvedValue({
    ...authFixture.user,
    display_name: "Новое имя",
  });
  vi.mocked(accountApi.changePassword).mockResolvedValue();
  vi.mocked(accountApi.regenerateRecoveryCode).mockResolvedValue(
    recoveryFixture,
  );
  vi.mocked(accountApi.revokeSession).mockResolvedValue();
  vi.mocked(accountApi.logoutAll).mockResolvedValue();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("показывает профиль и сессии из fixture; почта только для чтения", async () => {
  mount();
  await loaded();
  expect(screen.getByLabelText("Имя")).toHaveValue(
    authFixture.user.display_name,
  );
  expect(screen.getByLabelText("Почта")).toHaveValue(authFixture.user.email);
  expect(screen.getByLabelText("Почта")).toHaveAttribute("readonly");
  expect(screen.getByText("Other browser")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Удалить аккаунт" }),
  ).toBeInTheDocument();
  expect(accountApi.listSessions).toHaveBeenCalledTimes(1);
});
async function openDeleteForm() {
  mount();
  await loaded();
  await userEvent.click(
    screen.getByRole("button", { name: "Удалить аккаунт" }),
  );
  const section = within(
    screen.getByRole("region", { name: "Удалить аккаунт" }),
  );
  const input = section.getByLabelText(/Текущий пароль/);
  const submit = section.getByRole("button", { name: "Подтвердить удаление" });
  return { section, input, submit };
}

it("не отправляет пустой пароль и удаляет введённый пароль при отмене", async () => {
  const { section, input, submit } = await openDeleteForm();
  await userEvent.click(submit);
  await userEvent.type(input, password);
  await userEvent.click(section.getByRole("button", { name: "Отмена" }));
  expect(accountApi.deleteMe).not.toHaveBeenCalled();
  await userEvent.click(
    section.getByRole("button", { name: "Удалить аккаунт" }),
  );
  expect(section.getByLabelText(/Текущий пароль/)).toHaveValue("");
});

it("завершает сессию и уведомляет вкладки только после подтверждения удаления сервером", async () => {
  const pending = deferred<void>();
  vi.mocked(accountApi.deleteMe).mockReturnValue(pending.promise);
  const { input, submit } = await openDeleteForm();
  await userEvent.type(input, password);
  await userEvent.click(submit);
  expect(accountApi.deleteMe).toHaveBeenCalledWith(
    password,
    expect.any(AbortSignal),
  );
  expect(submit).toBeDisabled();
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(sync.publish).not.toHaveBeenCalled();
  await act(async () => pending.resolve());
  await waitFor(() =>
    expect(screen.getByTestId("path")).toHaveTextContent("/login"),
  );
  expect(sync.publish).toHaveBeenCalledTimes(1);
  expect(authApi.logout).not.toHaveBeenCalled();
  expect(input).not.toBeInTheDocument();
});

it.each([
  [
    409,
    "ownership_transfer_required",
    /передайте.*владен|передайте.*владельца/i,
  ],
  [401, "invalid_credentials", /неверный текущий пароль/i],
] as const)(
  "при %s сохраняет сессию и очищает пароль",
  async (status, code, message) => {
    vi.mocked(accountApi.deleteMe).mockRejectedValue(
      new ApiRequestError(status, "error", undefined, { code }),
    );
    const { section, input, submit } = await openDeleteForm();
    await userEvent.type(input, password);
    await userEvent.click(submit);
    expect(await section.findByText(message)).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(input).toHaveValue("");
    expect(screen.getByTestId("path")).toHaveTextContent("/account");
    expect(sync.publish).not.toHaveBeenCalled();
    expect(accountApi.deleteMe).toHaveBeenCalledTimes(1);
  },
);
it("меняет только display_name без выдуманной версии и сохраняет текущую сессию", async () => {
  mount();
  await loaded();
  await userEvent.clear(screen.getByLabelText("Имя"));
  await userEvent.type(screen.getByLabelText("Имя"), "  Новое имя  ");
  await userEvent.click(screen.getByRole("button", { name: "Сохранить имя" }));
  await screen.findByText("Имя сохранено.");
  expect(accountApi.updateMe).toHaveBeenCalledWith(
    { display_name: "Новое имя" },
    expect.any(AbortSignal),
  );
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
});
it("новый пароль читает из DOM при автозаполнении без onChange", async () => {
  mount();
  await loaded();
  (screen.getByLabelText("Текущий пароль") as HTMLInputElement).value =
    "current password";
  (screen.getByLabelText("Новый пароль") as HTMLInputElement).value = password;
  await userEvent.click(
    screen.getByRole("button", { name: "Изменить пароль" }),
  );
  await screen.findByText("Пароль изменён. Остальные сессии завершены.");
  expect(accountApi.changePassword).toHaveBeenCalledWith(
    { current_password: "current password", new_password: password },
    expect.any(AbortSignal),
  );
  expect(screen.getByLabelText("Текущий пароль")).toHaveValue("");
  expect(screen.getByLabelText("Новый пароль")).toHaveValue("");
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
});
it("invalid_credentials показывает ошибку операции и не выбрасывает из аккаунта", async () => {
  vi.mocked(accountApi.changePassword).mockRejectedValue(
    new ApiRequestError(401, "bad", undefined, {
      code: "invalid_credentials",
      requestId: "trace-id",
    }),
  );
  mount();
  await loaded();
  await userEvent.type(screen.getByLabelText("Текущий пароль"), "wrong");
  await userEvent.type(screen.getByLabelText("Новый пароль"), password);
  await userEvent.click(
    screen.getByRole("button", { name: "Изменить пароль" }),
  );
  await screen.findByText("Неверный текущий пароль.");
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(screen.getByText("trace-id")).toBeInTheDocument();
});
it("короткий новый пароль блокируется до API", async () => {
  mount();
  await loaded();
  fireEvent.change(screen.getByLabelText("Текущий пароль"), {
    target: { value: "current" },
  });
  fireEvent.change(screen.getByLabelText("Новый пароль"), {
    target: { value: "short" },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Изменить пароль" }),
  );
  await screen.findByText("Пароль должен содержать не менее 15 символов.");
  expect(accountApi.changePassword).not.toHaveBeenCalled();
});
it("выпускает код один раз, требует подтверждения и не сохраняет его в storage", async () => {
  const storage = vi.spyOn(Storage.prototype, "setItem");
  mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  await screen.findByText(recoveryFixture.recovery_code);
  expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(true);
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Код восстановления сохранён" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Продолжить" }));
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  expect(storage).not.toHaveBeenCalled();
  expect(accountApi.regenerateRecoveryCode).toHaveBeenCalledTimes(1);
});
it("отмена подтверждения не выпускает новый код", async () => {
  vi.mocked(window.confirm).mockReturnValue(false);
  mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  expect(accountApi.regenerateRecoveryCode).not.toHaveBeenCalled();
});
it("отзыв чужой сессии перечитывает список и сохраняет текущую", async () => {
  vi.mocked(accountApi.listSessions)
    .mockResolvedValueOnce({ items: [sessionFixture, otherSession] })
    .mockResolvedValue({ items: [sessionFixture] });
  mount();
  await loaded();
  await userEvent.click(
    screen.getByRole("button", { name: "Завершить сессию", exact: true }),
  );
  await screen.findByText("Сессия завершена.");
  await waitFor(() =>
    expect(screen.queryByText("Other browser")).not.toBeInTheDocument(),
  );
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(accountApi.revokeSession).toHaveBeenCalledWith(
    otherSession.id,
    expect.any(AbortSignal),
  );
});
it.each(["current", "all"])(
  "выход %s очищает UI и не показывает сообщение об истечении",
  async (kind) => {
    mount();
    await loaded();
    await userEvent.click(
      screen.getByRole("button", {
        name:
          kind === "current"
            ? "Завершить текущую сессию"
            : "Выйти на всех устройствах",
      }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("path")).toHaveTextContent("/login"),
    );
    expect(screen.queryByText(authFixture.user.email)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Сессия истекла или была завершена/),
    ).not.toBeInTheDocument();
  },
);
it("принудительное завершение объясняет причину и сохраняет безопасный возврат /account", async () => {
  mount();
  await loaded();
  act(() => notifySessionExpired());
  await screen.findByText("Сессия истекла или была завершена. Войдите снова.");
  expect(screen.getByTestId("path")).toHaveTextContent("/login");
});
it("событие другой вкладки не прерывает выпуск кода, перепроверка той же личности его сохраняет", async () => {
  const code = deferred<RecoveryCodeResponse>();
  const me = deferred<AuthResponse>();
  vi.mocked(accountApi.regenerateRecoveryCode).mockReturnValueOnce(
    code.promise,
  );
  mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  const signal = vi.mocked(accountApi.regenerateRecoveryCode).mock.calls[0][1];
  vi.mocked(authApi.getMe).mockReturnValueOnce(me.promise);
  act(() => sync.peer?.());
  expect(signal?.aborted).toBe(false);
  await act(async () => code.resolve(recoveryFixture));
  await waitFor(() => expect(authApi.getMe).toHaveBeenCalledTimes(2));
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  await act(async () => me.resolve(authFixture));
  await screen.findByText(recoveryFixture.recovery_code);
  expect(accountApi.regenerateRecoveryCode).toHaveBeenCalledTimes(1);
});
it("смена пользователя удаляет несохранённый код и прежний профиль", async () => {
  mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  await screen.findByText(recoveryFixture.recovery_code);
  const other = {
    ...authFixture,
    user: {
      ...authFixture.user,
      id: "new-user",
      email: "other@example.test",
      display_name: "Другой пользователь",
    },
    personal_workspace_id: "other-workspace",
  };
  vi.mocked(authApi.getMe).mockResolvedValueOnce(other);
  act(() => sync.peer?.());
  await screen.findByDisplayValue("other@example.test");
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByDisplayValue(authFixture.user.email),
  ).not.toBeInTheDocument();
});

it("не показывает новый код, если проверка после операции обнаруживает другого владельца cookie", async () => {
  const me = deferred<AuthResponse>();
  mount();
  await loaded();
  vi.mocked(authApi.getMe).mockReturnValueOnce(me.promise);
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  await waitFor(() => expect(authApi.getMe).toHaveBeenCalledTimes(2));
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  await act(async () =>
    me.resolve({
      ...authFixture,
      user: {
        ...authFixture.user,
        id: "other-owner",
        email: "different@example.test",
      },
    }),
  );
  await screen.findByDisplayValue("different@example.test");
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
});

it("version_conflict перечитывает профиль и не повторяет PATCH автоматически", async () => {
  vi.mocked(accountApi.updateMe).mockRejectedValue(
    new ApiRequestError(409, "conflict", undefined, {
      code: "version_conflict",
    }),
  );
  mount();
  await loaded();
  vi.mocked(authApi.getMe).mockResolvedValueOnce({
    ...authFixture,
    user: { ...authFixture.user, display_name: "Имя с сервера" },
  });
  await userEvent.clear(screen.getByLabelText("Имя"));
  await userEvent.type(screen.getByLabelText("Имя"), "Мой вариант");
  await userEvent.click(screen.getByRole("button", { name: "Сохранить имя" }));
  await screen.findByDisplayValue("Имя с сервера");
  await screen.findByText(/Данные изменились/);
  expect(accountApi.updateMe).toHaveBeenCalledTimes(1);
});

it("csrf_failed предлагает повтор операции без автоматического изменения данных", async () => {
  vi.mocked(accountApi.updateMe).mockRejectedValueOnce(
    new ApiRequestError(403, "csrf", undefined, { code: "csrf_failed" }),
  );
  mount();
  await loaded();
  await userEvent.click(screen.getByRole("button", { name: "Сохранить имя" }));
  await screen.findByText("Не удалось подтвердить запрос. Повторите действие.");
  expect(accountApi.updateMe).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: "Сохранить имя" }));
  await screen.findByText("Имя сохранено.");
  expect(accountApi.updateMe).toHaveBeenCalledTimes(2);
});

it("404 отзыва сессии сохраняет профиль и сверяет список с сервером", async () => {
  vi.mocked(accountApi.revokeSession).mockRejectedValue(
    new ApiRequestError(404, "missing", undefined, {
      code: "session_not_found",
    }),
  );
  mount();
  await loaded();
  vi.mocked(accountApi.listSessions).mockResolvedValue({
    items: [sessionFixture],
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Завершить сессию", exact: true }),
  );
  await screen.findByText("Запрошенные данные не найдены.");
  await waitFor(() =>
    expect(screen.queryByText("Other browser")).not.toBeInTheDocument(),
  );
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
});

it("переход в библиотеку и Назад во время выпуска кода не размонтируют страницу и не отменяют запрос", async () => {
  const result = deferred<RecoveryCodeResponse>();
  vi.mocked(accountApi.regenerateRecoveryCode).mockReturnValueOnce(
    result.promise,
  );
  const { router } = mount(["/not-found", "/account"]);
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  const signal = vi.mocked(accountApi.regenerateRecoveryCode).mock.calls[0][1];
  await userEvent.click(screen.getByRole("button", { name: /Мои документы/ }));
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(signal?.aborted).toBe(false);
  await act(async () => {
    await router.navigate(
      `/w/${authFixture.personal_workspace_id}/chats/cccccccc-cccc-4ccc-8ccc-cccccccccccc`,
    );
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(signal?.aborted).toBe(false);
  await act(async () => {
    await router.navigate(-1);
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  expect(signal?.aborted).toBe(false);
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  await act(async () => result.resolve(recoveryFixture));
  await screen.findByText(recoveryFixture.recovery_code);
  expect(accountApi.regenerateRecoveryCode).toHaveBeenCalledTimes(1);
  await act(async () => {
    await router.navigate(`/w/${authFixture.personal_workspace_id}/library`);
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/account");
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Код восстановления сохранён" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Продолжить" }));
  const cleared = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(cleared);
  expect(cleared.defaultPrevented).toBe(false);
  await act(async () => {
    await router.navigate("/not-found");
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/not-found");
});

it("ошибка выпуска кода снимает блокировку переходов и предупреждение закрытия", async () => {
  vi.mocked(accountApi.regenerateRecoveryCode).mockRejectedValueOnce(
    new ApiRequestError(401, "bad", undefined, { code: "invalid_credentials" }),
  );
  const { router } = mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "wrong",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  await screen.findByText("Неверный текущий пароль.");
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(false);
  await act(async () => {
    await router.navigate("/not-found");
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/not-found");
});

it("блокировка выпуска не препятствует принудительному выходу и не показывает поздний код", async () => {
  const result = deferred<RecoveryCodeResponse>();
  vi.mocked(accountApi.regenerateRecoveryCode).mockReturnValueOnce(
    result.promise,
  );
  mount();
  await loaded();
  await userEvent.type(
    screen.getByLabelText("Пароль для нового кода"),
    "current password",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Выпустить новый код" }),
  );
  act(() => notifySessionExpired());
  await waitFor(() =>
    expect(screen.getByTestId("path")).toHaveTextContent("/login"),
  );
  await act(async () => result.resolve(recoveryFixture));
  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(false);
});
