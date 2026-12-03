import { useState } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ApiRequestError } from "../../api/errors";
import { AuthEntry } from "./AuthEntry";
import type { AuthMode } from "./AuthEntry";
import type { LoginRequest, RegisterRequest } from "../../types/api-v1";

const onLogin = vi.fn<(data: LoginRequest) => Promise<void>>();
const onRegister = vi.fn<(data: RegisterRequest) => Promise<void>>();

const email = "autofill@findocs.example";
const password = "password-from-browser-123";

function Host({ initial = "login" }: { initial?: AuthMode }) {
  const [mode, setMode] = useState(initial);

  return (
    <AuthEntry
      mode={mode}
      onModeChange={setMode}
      onLogin={onLogin}
      onRegister={onRegister}
    />
  );
}

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

// Имитируем изменение значения браузером без события input/change для React.
function autofill(label: string, value: string) {
  const input = screen.getByLabelText(label, {
    exact: true,
  }) as HTMLInputElement;

  input.value = value;
}

it("отправляет автозаполненные данные и очищает оба поля при неверном пароле", async () => {
  onLogin.mockRejectedValue(
    new ApiRequestError(401, "invalid", undefined, {
      code: "invalid_credentials",
    }),
  );

  render(<Host />);
  autofill("Почта", email);
  autofill("Пароль", password);

  await userEvent.click(
    screen.getByRole("button", { name: "Войти", exact: true }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Неверный email или пароль.",
  );
  expect(onLogin).toHaveBeenCalledWith({ email, password });
  expect(screen.getByLabelText("Почта")).toHaveValue("");
  expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");
});

it("при переключении сохраняет автозаполненные почту и имя, очищая пароль", async () => {
  render(<Host />);
  autofill("Почта", email);
  autofill("Пароль", password);

  await userEvent.click(
    screen.getByRole("button", { name: "Регистрация", exact: true }),
  );

  expect(screen.getByLabelText("Почта")).toHaveValue(email);
  expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");

  autofill("Имя", "Анна");

  await userEvent.click(
    screen.getByRole("button", { name: "Вход", exact: true }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Регистрация", exact: true }),
  );

  expect(screen.getByLabelText("Имя", { exact: true })).toHaveValue("Анна");
  expect(screen.getByLabelText("Почта")).toHaveValue(email);
});

it("ручной ввод пароля не стирает почту, подставленную браузером", async () => {
  render(<Host />);
  autofill("Почта", email);

  await userEvent.type(
    screen.getByLabelText("Пароль", { exact: true }),
    password,
  );

  expect(screen.getByLabelText("Почта")).toHaveValue(email);

  await userEvent.click(
    screen.getByRole("button", { name: "Войти", exact: true }),
  );

  expect(onLogin).toHaveBeenCalledWith({ email, password });
});

it("сохраняет автозаполненные поля регистрации после отказа сервера", async () => {
  onRegister.mockRejectedValue(
    new ApiRequestError(409, "taken", undefined, {
      code: "email_taken",
    }),
  );

  render(<Host initial="register" />);
  autofill("Имя", "Анна");
  autofill("Почта", email);
  autofill("Пароль", password);

  await userEvent.click(
    screen.getByRole("button", { name: "Зарегистрироваться" }),
  );

  expect(
    await screen.findByText("Этот адрес уже зарегистрирован."),
  ).toBeInTheDocument();

  expect(onRegister).toHaveBeenCalledWith({
    display_name: "Анна",
    email,
    password,
  });

  expect(screen.getByLabelText("Имя", { exact: true })).toHaveValue("Анна");
  expect(screen.getByLabelText("Почта")).toHaveValue(email);
  expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue(
    password,
  );
});

it("показ пароля не теряет значения, подставленные браузером", async () => {
  render(<Host />);
  autofill("Почта", email);
  autofill("Пароль", password);

  await userEvent.click(
    screen.getByRole("button", { name: "Показать пароль" }),
  );

  expect(screen.getByLabelText("Почта")).toHaveValue(email);
  expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue(
    password,
  );
  expect(screen.getByLabelText("Пароль", { exact: true })).toHaveAttribute(
    "type",
    "text",
  );
});
