import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import authFixture from "../../qa/contracts/fixtures/auth_response.json";
import { authApi } from "./api/auth";
import { ApiNetworkError, ApiRequestError } from "./api/errors";
import { notifySessionExpired } from "./api/session-events";
import { AuthProvider } from "./auth/AuthProvider";
import { AppRoutes } from "./AppRoutes";
import { request } from "./api/client";
import workspaceFixture from "../../qa/contracts/fixtures/workspace.json";
import { workspacesApi } from "./api/workspaces";
import { documentsApi } from "./api/documents";
import chatFixture from "../../qa/contracts/fixtures/chat.json";
import { chatsApi } from "./api/chats";
import { messagesApi } from "./api/messages";

vi.mock("./api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
  },
}));

vi.mock("./api/config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

vi.mock("./api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn(),
    getWorkspace: vi.fn(),
  },
}));

vi.mock("./api/documents", () => ({
  documentsApi: {
    listDocuments: vi.fn(),
  },
}));

vi.mock("./api/chats", () => ({
  chatsApi: {
    getChat: vi.fn(),
    listChats: vi.fn(),
    createChat: vi.fn(),
  },
}));

vi.mock("./api/messages", () => ({
  messagesApi: {
    listMessages: vi.fn(),
    getSource: vi.fn(),
  },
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
  vi.mocked(chatsApi.getChat).mockResolvedValue(chatFixture);
  vi.mocked(chatsApi.listChats).mockResolvedValue({
    items: [chatFixture],
    next_cursor: null,
  });
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });

  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspaceFixture);

  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [],
    total: 0,
    next_cursor: null,
  });
  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
  vi.mocked(authApi.login).mockResolvedValue(response());
  vi.mocked(authApi.logout).mockResolvedValue();

  // Любой случайный запрос старого App сделает тест красным.
  vi.stubGlobal(
    "fetch",
    vi.fn().mockRejectedValue(new Error("Unexpected request")),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function Location() {
  return <p data-testid="pathname">{useLocation().pathname}</p>;
}

function mount(path = "/") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <AppRoutes />
        <Location />
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function login() {
  await screen.findByRole("heading", { name: "Добро пожаловать!" });

  await userEvent.type(screen.getByLabelText("Почта"), authFixture.user.email);
  await userEvent.type(
    screen.getByLabelText("Пароль", { exact: true }),
    "test-password-for-findocs",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Войти", exact: true }),
  );

  await screen.findByRole("main", {
    name: /Библиотека документов|Чат/,
  });
}

it("открывает вход с корневого адреса", async () => {
  mount();

  expect(
    await screen.findByRole("heading", { name: "Добро пожаловать!" }),
  ).toBeInTheDocument();
  expect(screen.getByTestId("pathname")).toHaveTextContent("/login");
});

it("регистрация открывается по прямой ссылке", async () => {
  mount("/register");

  expect(
    await screen.findByRole("heading", { name: "Создайте аккаунт" }),
  ).toBeInTheDocument();
});

it("страница сброса пароля доступна без сессии", async () => {
  mount("/set-password");

  expect(
    await screen.findByRole("heading", { name: "Ссылка недействительна" }),
  ).toBeInTheDocument();
});

it("после входа возвращает пользователя на защищённый адрес его чата", async () => {
  const chat = `/w/${authFixture.personal_workspace_id}/chats/44444444-4444-4444-8444-444444444444`;

  vi.mocked(chatsApi.getChat).mockResolvedValue({
    ...chatFixture,
    id: chat.split("/").at(-1)!,
  });

  mount(chat);
  await login();
  await screen.findByRole("heading", { name: chatFixture.title });

  expect(screen.getByTestId("pathname")).toHaveTextContent(chat);
  expect(fetch).not.toHaveBeenCalled();
});

it("адрес чужого workspace заменяет личной библиотекой", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue(response());

  mount("/w/55555555-5555-4555-8555-555555555555/library");

  await screen.findByRole("heading", {
    name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
  });

  expect(screen.getByTestId("pathname")).toHaveTextContent(library);
  expect(fetch).not.toHaveBeenCalled();
});

it("выход возвращает на форму входа", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue(response());

  mount(library);

  await screen.findByRole("heading", {
    name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Выйти", exact: true }),
  );

  expect(
    await screen.findByRole("heading", { name: "Добро пожаловать!" }),
  ).toBeInTheDocument();
  expect(authApi.logout).toHaveBeenCalledTimes(1);
});

it("сбой выхода сохраняет экран и позволяет повторить", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue(response());
  vi.mocked(authApi.logout).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount(library);

  await screen.findByRole("heading", {
    name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Выйти", exact: true }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Не удалось связаться с сервером",
  );
  expect(
    screen.getByRole("heading", {
      name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
    }),
  ).toBeInTheDocument();

  await userEvent.click(
    screen.getByRole("button", { name: "Выйти", exact: true }),
  );

  expect(
    await screen.findByRole("heading", { name: "Добро пожаловать!" }),
  ).toBeInTheDocument();
});

it("потеря сессии закрывает защищённую страницу", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue(response());

  mount(library);
  await screen.findByRole("heading", {
    name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
  });

  act(() => notifySessionExpired());

  expect(
    await screen.findByRole("heading", { name: "Добро пожаловать!" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(authFixture.user.email)).not.toBeInTheDocument();
});

it("для неизвестного адреса показывает отдельный экран", async () => {
  mount("/unknown");

  expect(
    await screen.findByRole("heading", { name: "Страница не найдена" }),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "На главную" }));

  expect(
    await screen.findByRole("heading", { name: "Добро пожаловать!" }),
  ).toBeInTheDocument();
});

it("при 403 от auth/me открывает вход и позволяет вернуться в библиотеку", async () => {
  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(403, "CSRF cookie invalid"),
  );

  mount(library);
  await login();

  expect(screen.getByTestId("pathname")).toHaveTextContent(library);
  expect(authApi.getMe).toHaveBeenCalledTimes(1);
  expect(authApi.login).toHaveBeenCalledTimes(1);
});

it.each(["unauthenticated", "session_expired"])(
  "HTTP 401 %s очищает авторизацию и возвращает со страницы библиотеки на вход",
  async (code) => {
    vi.mocked(authApi.getMe).mockResolvedValue(response());

    mount(library);

    await screen.findByRole("heading", {
      name: /Вы вошли в FinDocs|Здесь будут ваши документы/,
    });

    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code,
            message: "Требуется вход в систему.",
          },
        }),
        {
          status: 401,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await act(async () => {
      await expect(
        request(
          `/v1/workspaces/${authFixture.personal_workspace_id}/documents`,
        ),
      ).rejects.toMatchObject({
        status: 401,
        code,
      });
    });

    expect(
      await screen.findByRole("heading", {
        name: "Добро пожаловать!",
      }),
    ).toBeInTheDocument();

    expect(screen.getByTestId("pathname")).toHaveTextContent("/login");
    expect(screen.queryByText(authFixture.user.email)).not.toBeInTheDocument();
  },
);

it("из библиотеки открывает список чатов и выбранную историю", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue(response());

  mount(library);
  await screen.findByText("Здесь будут ваши документы");

  await userEvent.click(
    screen.getByRole("link", { name: "Чаты", exact: true }),
  );
  await userEvent.click(
    await screen.findByRole("link", { name: chatFixture.title }),
  );
  await screen.findByRole("heading", { name: chatFixture.title });

  expect(screen.getByTestId("pathname")).toHaveTextContent(
    `/w/${authFixture.personal_workspace_id}/chats/${chatFixture.id}`,
  );
  expect(messagesApi.listMessages).toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
});

it("после входа возвращает на отдельный список чатов без автоматического выбора разговора", async () => {
  const target = `/w/${authFixture.personal_workspace_id}/chats`;
  mount(target);
  await login();
  await screen.findByRole("heading", { name: "Ваши чаты" });
  expect(screen.getByTestId("pathname")).toHaveTextContent(target);
  expect(
    screen.getByRole("region", { name: "Список чатов" }),
  ).toBeInTheDocument();
  expect(messagesApi.listMessages).not.toHaveBeenCalled();
  expect(chatsApi.getChat).not.toHaveBeenCalled();
});
