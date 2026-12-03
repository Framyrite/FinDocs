import { useState } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthEntry } from "./AuthEntry";
import type { AuthMode } from "./AuthEntry";
import { ApiRequestError } from "../../api/errors";
import type { LoginRequest, RegisterRequest } from "../../types/api-v1";

const onLogin = vi.fn<(data: LoginRequest) => Promise<void>>();
const onRegister = vi.fn<(data: RegisterRequest) => Promise<void>>();

// Небольшой родитель управляет переключением так же, как будущая страница.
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
  vi.useRealTimers();
});

async function fillLogin() {
  await userEvent.type(screen.getByLabelText("Почта"), "anna@findocs.example");

  await userEvent.type(
    screen.getByLabelText("Пароль", { exact: true }),
    "test-password-for-findocs",
  );
}

describe("Формы авторизации", () => {
  it("при переключении сохраняет email и очищает пароль", async () => {
    render(<Host />);
    await fillLogin();

    await userEvent.click(
      screen.getByRole("button", { name: "Регистрация", exact: true }),
    );

    expect(screen.getByLabelText("Почта")).toHaveValue("anna@findocs.example");
    expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");
    expect(screen.getByLabelText("Имя", { exact: true })).toBeInTheDocument();
  });

  it("позволяет показать пароль и снова скрыть его", async () => {
    render(<Host />);

    const input = screen.getByLabelText("Пароль", { exact: true });
    expect(input).toHaveAttribute("type", "password");

    await userEvent.click(
      screen.getByRole("button", { name: "Показать пароль" }),
    );

    expect(input).toHaveAttribute("type", "text");

    await userEvent.click(
      screen.getByRole("button", { name: "Скрыть пароль" }),
    );

    expect(input).toHaveAttribute("type", "password");
  });

  it("проверяет обязательные поля до отправки и ставит фокус на ошибку", async () => {
    render(<Host initial="register" />);

    await userEvent.click(
      screen.getByRole("button", { name: "Зарегистрироваться" }),
    );

    expect(screen.getByLabelText("Имя", { exact: true })).toHaveFocus();
    expect(onRegister).not.toHaveBeenCalled();

    expect(screen.getByLabelText("Почта")).toHaveAttribute(
      "aria-invalid",
      "true",
    );
  });

  it("отклоняет короткий пароль при регистрации", async () => {
    render(<Host initial="register" />);

    await userEvent.type(screen.getByLabelText("Имя", { exact: true }), "Анна");
    await userEvent.type(
      screen.getByLabelText("Почта"),
      "anna@findocs.example",
    );
    await userEvent.type(
      screen.getByLabelText("Пароль", { exact: true }),
      "short",
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Зарегистрироваться" }),
    );

    expect(
      screen.getByText("Пароль должен содержать не менее 15 символов."),
    ).toBeInTheDocument();

    expect(onRegister).not.toHaveBeenCalled();
  });

  it("передаёт поля по контракту без пробелов по краям имени и email", async () => {
    onRegister.mockResolvedValue();

    render(<Host initial="register" />);

    fireEvent.change(screen.getByLabelText("Имя", { exact: true }), {
      target: { value: " Анна " },
    });

    fireEvent.change(screen.getByLabelText("Почта"), {
      target: { value: " anna@findocs.example " },
    });

    await userEvent.type(
      screen.getByLabelText("Пароль", { exact: true }),
      "test-password-for-findocs",
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Зарегистрироваться" }),
    );

    expect(onRegister).toHaveBeenCalledWith({
      display_name: "Анна",
      email: "anna@findocs.example",
      password: "test-password-for-findocs",
    });

    expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");
  });

  it("показывает одинаковую ошибку неверных данных входа и очищает оба поля", async () => {
    onLogin.mockRejectedValue(
      new ApiRequestError(401, "error", undefined, {
        code: "invalid_credentials",
      }),
    );

    render(<Host />);
    await fillLogin();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Неверный email или пароль.",
    );
    expect(screen.getByLabelText("Почта")).toHaveValue("");
    expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");
  });

  it.each([
    ["email_taken", "", "Почта", "Этот адрес уже зарегистрирован."],
    [
      "weak_password",
      "compromised",
      "Пароль",
      "Выберите менее распространённый пароль.",
    ],
    [
      "weak_password",
      "contains_personal_data",
      "Пароль",
      "Пароль не должен содержать имя или email.",
    ],
    ["weak_password", "unknown_reason", "Пароль", "Выберите другой пароль."],
    ["weak_password", "toString", "Пароль", "Выберите другой пароль."],
  ])(
    "отображает ошибку %s (%s) рядом с полем",
    async (code, reason, field, message) => {
      onRegister.mockRejectedValue(
        new ApiRequestError(
          code === "email_taken" ? 409 : 422,
          "error",
          undefined,
          { code, details: { reason } },
        ),
      );

      render(<Host initial="register" />);

      await userEvent.type(
        screen.getByLabelText("Имя", { exact: true }),
        "Анна",
      );
      await fillLogin();

      await userEvent.click(
        screen.getByRole("button", { name: "Зарегистрироваться" }),
      );

      expect(await screen.findByText(message)).toBeInTheDocument();

      expect(screen.getByLabelText(field, { exact: true })).toHaveAttribute(
        "aria-invalid",
        "true",
      );
    },
  );

  it("показывает закрытую регистрацию как общую ошибку", async () => {
    onRegister.mockRejectedValue(
      new ApiRequestError(403, "error", undefined, {
        code: "registration_closed",
      }),
    );

    render(<Host initial="register" />);

    await userEvent.type(screen.getByLabelText("Имя", { exact: true }), "Анна");
    await fillLogin();

    await userEvent.click(
      screen.getByRole("button", { name: "Зарегистрироваться" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Регистрация временно закрыта.",
    );
  });

  it("не показывает отмену запроса как ошибку входа", async () => {
    onLogin.mockRejectedValue(
      Object.assign(new Error("cancelled"), { name: "AbortError" }),
    );

    render(<Host />);
    await fillLogin();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    expect(
      screen.getByRole("button", { name: "Войти", exact: true }),
    ).toBeEnabled();
  });

  it("во время запроса блокирует повторную отправку и переключение формы", async () => {
    let done!: () => void;

    onLogin.mockReturnValue(
      new Promise<void>((resolve) => {
        done = resolve;
      }),
    );

    render(<Host />);
    await fillLogin();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(screen.getByRole("button", { name: "Входим…" })).toBeDisabled();

    expect(
      screen.getByRole("button", { name: "Регистрация", exact: true }),
    ).toBeDisabled();

    fireEvent.submit(screen.getByRole("form", { name: "Вход" }));

    expect(onLogin).toHaveBeenCalledTimes(1);

    await act(async () => done());
  });

  it("при 429 отсчитывает Retry-After и затем разрешает повтор", async () => {
    vi.useFakeTimers();

    onLogin.mockRejectedValue(
      new ApiRequestError(429, "error", undefined, {
        code: "too_many_requests",
        retryAfterSeconds: 2,
      }),
    );

    render(<Host />);

    fireEvent.change(screen.getByLabelText("Почта"), {
      target: { value: "anna@findocs.example" },
    });

    fireEvent.change(screen.getByLabelText("Пароль", { exact: true }), {
      target: { value: "password" },
    });

    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "Вход" }));
    });

    expect(
      screen.getByRole("button", { name: "Повторить через 2 с" }),
    ).toBeDisabled();

    fireEvent.click(
      screen.getByRole("button", { name: "Регистрация", exact: true }),
    );

    expect(
      screen.getByRole("button", { name: "Зарегистрироваться" }),
    ).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Вход", exact: true }));

    expect(
      screen.getByRole("button", { name: "Повторить через 2 с" }),
    ).toBeDisabled();

    await act(async () => {
      vi.advanceTimersByTime(2100);
    });

    expect(
      screen.getByRole("button", { name: "Войти", exact: true }),
    ).toBeEnabled();
  });
});
