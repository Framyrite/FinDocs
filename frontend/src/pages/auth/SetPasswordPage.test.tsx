import { StrictMode } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import recoveryFixture from "../../../../qa/contracts/fixtures/recovery_code_response.json";
import { authApi } from "../../api/auth";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { AuthProvider } from "../../auth/AuthProvider";
import { SetPasswordPage } from "./SetPasswordPage";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), setPasswordWithToken: vi.fn() },
}));

const token = "a".repeat(43);
const password = "new-password-for-findocs";

beforeEach(() => {
  vi.resetAllMocks();

  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
  vi.mocked(authApi.setPasswordWithToken).mockResolvedValue(recoveryFixture);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.replaceState(null, "", "/");
});

// Кнопка существует только в тесте для проверки ухода со страницы.
function Exit() {
  const navigate = useNavigate();

  return <button onClick={() => navigate("/login")}>Уйти со страницы</button>;
}

function mount(suffix = `#token=${token}`) {
  window.history.replaceState({ idx: 0 }, "", `/set-password${suffix}`);

  return render(
    <StrictMode>
      <MemoryRouter initialEntries={["/set-password"]}>
        <AuthProvider>
          <Routes>
            <Route
              path="/set-password"
              element={
                <>
                  <Exit />
                  <SetPasswordPage />
                </>
              }
            />
            <Route path="/login" element={<h1>Страница входа</h1>} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </StrictMode>,
  );
}

async function submit(value = password) {
  await userEvent.type(
    screen.getByLabelText("Новый пароль", { exact: true }),
    value,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  );
}

it("в StrictMode читает fragment до очистки адреса и отправляет токен только в теле", async () => {
  mount();

  expect(window.location.hash).toBe("");
  expect(window.location.search).toBe("");

  await submit();

  expect(
    await screen.findByText(recoveryFixture.recovery_code),
  ).toBeInTheDocument();

  expect(authApi.setPasswordWithToken).toHaveBeenCalledWith(
    { token, new_password: password },
    expect.any(AbortSignal),
  );

  expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();

  await userEvent.click(screen.getByLabelText("Код восстановления сохранён"));
  await userEvent.click(screen.getByRole("button", { name: "Продолжить" }));

  expect(
    await screen.findByRole("heading", { name: "Страница входа" }),
  ).toBeInTheDocument();

  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();

  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});

it.each(["", "#token=short", `?token=${token}`])(
  "не отправляет запрос при недопустимой ссылке %s",
  async (suffix) => {
    mount(suffix);

    expect(
      screen.getByRole("heading", { name: "Ссылка недействительна" }),
    ).toBeInTheDocument();

    expect(window.location.search).toBe("");
    expect(window.location.hash).toBe("");
    expect(authApi.setPasswordWithToken).not.toHaveBeenCalled();

    await userEvent.click(
      screen.getByRole("button", { name: "Перейти ко входу" }),
    );

    expect(
      await screen.findByRole("heading", { name: "Страница входа" }),
    ).toBeInTheDocument();
  },
);

it.each(["short", "a".repeat(129)])(
  "проверяет длину пароля до отправки: %s",
  async (value) => {
    mount();
    await submit(value);

    expect(
      screen.getByLabelText("Новый пароль", { exact: true }),
    ).toHaveAttribute("aria-invalid", "true");

    expect(authApi.setPasswordWithToken).not.toHaveBeenCalled();
  },
);

it("при отказе сервера по токену убирает форму и предлагает получить новую ссылку", async () => {
  vi.mocked(authApi.setPasswordWithToken).mockRejectedValue(
    new ApiRequestError(400, "invalid", undefined, {
      code: "invalid_or_expired_token",
    }),
  );

  mount();
  await submit();

  expect(
    await screen.findByRole("heading", { name: "Ссылка недействительна" }),
  ).toBeInTheDocument();

  expect(
    screen.queryByLabelText("Новый пароль", { exact: true }),
  ).not.toBeInTheDocument();
});

it.each(["compromised", "toString"])(
  "отображает weak_password с причиной %s без обращения к свойствам прототипа",
  async (reason) => {
    vi.mocked(authApi.setPasswordWithToken).mockRejectedValue(
      new ApiRequestError(422, "weak", undefined, {
        code: "weak_password",
        details: { reason },
      }),
    );

    mount();
    await submit();

    expect(
      await screen.findByText(
        reason === "compromised"
          ? "Выберите менее распространённый пароль."
          : "Выберите другой пароль.",
      ),
    ).toBeInTheDocument();
  },
);

it("при сетевом сбое сохраняет ввод и позволяет повторить запрос", async () => {
  vi.mocked(authApi.setPasswordWithToken).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount();
  await submit();

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Не удалось связаться с сервером",
  );

  expect(screen.getByLabelText("Новый пароль", { exact: true })).toHaveValue(
    password,
  );

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  );

  expect(
    await screen.findByText(recoveryFixture.recovery_code),
  ).toBeInTheDocument();

  expect(authApi.setPasswordWithToken).toHaveBeenCalledTimes(2);
});

it("соблюдает Retry-After и снова разрешает отправку после ожидания", async () => {
  vi.useFakeTimers();

  vi.mocked(authApi.setPasswordWithToken).mockRejectedValue(
    new ApiRequestError(429, "rate", undefined, { retryAfterSeconds: 2 }),
  );

  mount();

  fireEvent.change(screen.getByLabelText("Новый пароль", { exact: true }), {
    target: { value: password },
  });

  await act(async () =>
    fireEvent.submit(
      screen.getByRole("form", { name: "Установка нового пароля" }),
    ),
  );

  expect(
    screen.getByRole("button", { name: "Повторить через 2 с" }),
  ).toBeDisabled();

  await act(async () => vi.advanceTimersByTime(2000));

  expect(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  ).toBeEnabled();
});

it("блокирует повторную отправку и игнорирует поздний ответ после ухода", async () => {
  let resolve!: (value: typeof recoveryFixture) => void;

  vi.mocked(authApi.setPasswordWithToken).mockReturnValue(
    new Promise((done) => {
      resolve = done;
    }),
  );

  mount();
  await submit();

  expect(screen.getByRole("button", { name: "Сохраняем…" })).toBeDisabled();

  fireEvent.submit(
    screen.getByRole("form", { name: "Установка нового пароля" }),
  );

  expect(authApi.setPasswordWithToken).toHaveBeenCalledTimes(1);

  const signal = vi.mocked(authApi.setPasswordWithToken).mock.calls[0][1];

  await userEvent.click(
    screen.getByRole("button", { name: "Уйти со страницы" }),
  );

  expect(signal?.aborted).toBe(true);

  await act(async () => resolve(recoveryFixture));

  await waitFor(() =>
    expect(
      screen.getByRole("heading", { name: "Страница входа" }),
    ).toBeInTheDocument(),
  );

  expect(
    screen.queryByText(recoveryFixture.recovery_code),
  ).not.toBeInTheDocument();
});

it("отправляет новый пароль, автозаполненный без onChange", async () => {
  mount();

  // Дожидаемся первоначальной проверки сессии перед автозаполнением.
  await act(async () => {});

  const input = screen.getByLabelText<HTMLInputElement>("Новый пароль", {
    exact: true,
  });

  input.value = password;

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  );

  expect(
    await screen.findByText(recoveryFixture.recovery_code),
  ).toBeInTheDocument();

  expect(authApi.setPasswordWithToken).toHaveBeenCalledWith(
    { token, new_password: password },
    expect.any(AbortSignal),
  );
});

it("проверяет длину автозаполненного пароля и сохраняет его при ошибке", async () => {
  mount();
  await act(async () => {});

  const input = screen.getByLabelText<HTMLInputElement>("Новый пароль", {
    exact: true,
  });

  input.value = "short";

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить пароль" }),
  );

  expect(
    screen.getByText("Пароль должен содержать не менее 15 символов."),
  ).toBeInTheDocument();

  expect(input).toHaveValue("short");
  expect(authApi.setPasswordWithToken).not.toHaveBeenCalled();
});

it("сохраняет автозаполнение при показе и скрытии пароля", async () => {
  mount();
  await act(async () => {});

  const input = screen.getByLabelText<HTMLInputElement>("Новый пароль", {
    exact: true,
  });

  input.value = password;

  await userEvent.click(
    screen.getByRole("button", { name: "Показать пароль" }),
  );

  expect(input).toHaveAttribute("type", "text");
  expect(input).toHaveValue(password);

  await userEvent.click(screen.getByRole("button", { name: "Скрыть пароль" }));

  expect(input).toHaveAttribute("type", "password");
  expect(input).toHaveValue(password);
});
