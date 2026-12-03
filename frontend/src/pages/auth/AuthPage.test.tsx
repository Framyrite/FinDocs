import { StrictMode } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import registerFixture from "../../../../qa/contracts/fixtures/register_response.json";
import { authApi } from "../../api/auth";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { notifySessionExpired } from "../../api/session-events";
import { AuthProvider } from "../../auth/AuthProvider";
import { AuthPage } from "./AuthPage";
import type { AuthResponse } from "../../types/api-v1";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), login: vi.fn(), register: vi.fn() },
}));

const library = `/w/${authFixture.personal_workspace_id}/library`;

function response() {
  return {
    ...authFixture,
    session_expires_at: new Date(Date.now() + 60_000).toISOString(),
  };
}

beforeEach(() => {
  vi.resetAllMocks();

  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
  vi.mocked(authApi.login).mockResolvedValue(response());
  vi.mocked(authApi.register).mockResolvedValue({
    ...response(),
    recovery_code: registerFixture.recovery_code,
  });
});

afterEach(cleanup);

// Тестовые конечные страницы показывают только адрес перехода, без библиотеки MVP 1.
function Destination() {
  const location = useLocation();

  return (
    <>
      <h1>Целевая страница</h1>
      <p>{location.pathname}</p>
      <pre data-testid="destination-state">
        {JSON.stringify(location.state)}
      </pre>
    </>
  );
}

function Back() {
  const navigate = useNavigate();

  return (
    <button type="button" onClick={() => navigate(-1)}>
      Назад в истории
    </button>
  );
}

function mount(entry = "/login", state?: unknown, entries?: string[]) {
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={entries || [{ pathname: entry, state }]}>
        <AuthProvider>
          <Back />

          <Routes>
            <Route path="/login" element={<AuthPage mode="login" />} />
            <Route path="/register" element={<AuthPage mode="register" />} />
            <Route path="/w/:workspaceId/library" element={<Destination />} />
            <Route
              path="/w/:workspaceId/chats/:chatId"
              element={<Destination />}
            />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </StrictMode>,
  );
}

async function fill() {
  await userEvent.type(screen.getByLabelText("Почта"), authFixture.user.email);
  await userEvent.type(
    screen.getByLabelText("Пароль", { exact: true }),
    "test-password-for-findocs",
  );
}

async function registerAccount() {
  await screen.findByRole("heading", { name: "Создайте аккаунт" });
  await userEvent.type(screen.getByLabelText("Имя", { exact: true }), "Анна");
  await fill();

  await userEvent.click(
    screen.getByRole("button", { name: "Зарегистрироваться" }),
  );

  await screen.findByRole("heading", { name: "Сохраните код восстановления" });
}

describe("Страницы входа и регистрации", () => {
  it("после входа открывает личную библиотеку", async () => {
    mount();
    await screen.findByRole("heading", { name: "Добро пожаловать!" });
    await fill();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(await screen.findByText(library)).toBeInTheDocument();
  });

  it("возвращает в чат своего workspace, переданный до входа", async () => {
    const path = `/w/${authFixture.personal_workspace_id}/chats/44444444-4444-4444-8444-444444444444`;

    mount("/login", { returnTo: path });
    await screen.findByRole("heading", { name: "Добро пожаловать!" });
    await fill();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(await screen.findByText(path)).toBeInTheDocument();
  });

  it("отбрасывает внешний адрес возврата", async () => {
    mount("/login", { returnTo: "https://example.com" });
    await screen.findByRole("heading", { name: "Добро пожаловать!" });
    await fill();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    expect(await screen.findByText(library)).toBeInTheDocument();
  });

  it("при переходе между формами сохраняет почту и очищает пароль", async () => {
    mount();
    await screen.findByRole("heading", { name: "Добро пожаловать!" });
    await fill();

    await userEvent.click(
      screen.getByRole("button", { name: "Регистрация", exact: true }),
    );

    expect(
      await screen.findByRole("heading", { name: "Создайте аккаунт" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Почта")).toHaveValue(authFixture.user.email);
    expect(screen.getByLabelText("Пароль", { exact: true })).toHaveValue("");
  });

  it("после регистрации ждёт подтверждения кода и только затем открывает библиотеку", async () => {
    mount("/register");
    await registerAccount();

    expect(
      screen.queryByRole("heading", { name: "Целевая страница" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(registerFixture.recovery_code)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();

    await userEvent.click(screen.getByLabelText("Код восстановления сохранён"));
    await userEvent.click(screen.getByRole("button", { name: "Продолжить" }));

    expect(await screen.findByText(library)).toBeInTheDocument();
    expect(
      screen.queryByText(registerFixture.recovery_code),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("destination-state")).not.toHaveTextContent(
      registerFixture.recovery_code,
    );
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("потеря сессии на показе кода удаляет код и возвращает на вход", async () => {
    mount("/register");
    await registerAccount();

    act(() => notifySessionExpired());

    expect(
      await screen.findByRole("heading", { name: "Добро пожаловать!" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(registerFixture.recovery_code),
    ).not.toBeInTheDocument();
  });

  it("при ошибке auth/me предлагает повторить проверку", async () => {
    vi.mocked(authApi.getMe).mockRejectedValue(
      new ApiNetworkError(new TypeError()),
    );

    mount();
    await screen.findByRole("heading", { name: "Не удалось проверить сессию" });

    vi.mocked(authApi.getMe).mockRejectedValue(
      new ApiRequestError(401, "unauthenticated"),
    );

    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));

    expect(
      await screen.findByRole("heading", { name: "Добро пожаловать!" }),
    ).toBeInTheDocument();
  });

  it("уже действующая сессия открывает личную библиотеку", async () => {
    vi.mocked(authApi.getMe).mockResolvedValue(response());

    mount();

    expect(await screen.findByText(library)).toBeInTheDocument();
  });

  it("уход через историю отменяет запрос и не принимает его поздний ответ", async () => {
    let resolve!: (value: AuthResponse) => void;

    vi.mocked(authApi.login).mockReturnValue(
      new Promise<AuthResponse>((done) => {
        resolve = done;
      }),
    );

    mount("/login", undefined, ["/register", "/login"]);
    await screen.findByRole("heading", { name: "Добро пожаловать!" });
    await fill();

    await userEvent.click(
      screen.getByRole("button", { name: "Войти", exact: true }),
    );

    const signal = vi.mocked(authApi.login).mock.calls[0][1];

    await userEvent.click(
      screen.getByRole("button", { name: "Назад в истории" }),
    );

    expect(signal?.aborted).toBe(true);

    await act(async () => resolve(response()));

    expect(
      screen.getByRole("heading", { name: "Создайте аккаунт" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Целевая страница" }),
    ).not.toBeInTheDocument();
  });
});
