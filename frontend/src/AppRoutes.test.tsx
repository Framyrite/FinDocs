vi.mock("./api/folders", () => ({ foldersApi: { list: vi.fn() } }));
import { foldersApi } from "./api/folders";
import documentFixture from "../../qa/contracts/fixtures/document.json";
import type { Document, DocumentPage, Workspace } from "./types/api-v1";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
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
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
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
    screen.getByRole("button", { name: "Чаты", exact: true }),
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

const team: Workspace = {
  ...workspaceFixture,
  id: "55555555-5555-4555-8555-555555555555",
  kind: "shared",
  name: "Общие материалы",
  my_role: "editor",
  member_count: 3,
};
const teamLibrary = `/w/${team.id}/library`;
const teamDocument: Document = {
  ...documentFixture,
  workspace_id: team.id,
  filename: "Материалы команды.txt",
  can_delete: false,
};
function betaSpaces(role: Workspace["my_role"] = "editor") {
  vi.mocked(authApi.getMe).mockResolvedValue(response());
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture, { ...team, my_role: role }],
  });
  vi.mocked(workspacesApi.getWorkspace).mockImplementation(async (id) =>
    id === team.id ? { ...team, my_role: role } : workspaceFixture,
  );
  vi.mocked(documentsApi.listDocuments).mockImplementation(async (id) => ({
    items: id === team.id ? [teamDocument] : [],
    total: id === team.id ? 1 : 0,
    next_cursor: null,
  }));
}
function pendingValue<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
it("Beta открывает доступное общее пространство по прямой ссылке без подмены личным", async () => {
  betaSpaces();
  mount(teamLibrary);
  await screen.findByRole("button", { name: teamDocument.filename });
  expect(screen.getByTestId("pathname")).toHaveTextContent(teamLibrary);
  expect(screen.getByLabelText("Рабочее пространство")).toHaveValue(team.id);
  expect(workspacesApi.listWorkspaces).toHaveBeenCalledOnce();
  expect(workspacesApi.getWorkspace).toHaveBeenCalledOnce();
  expect(fetch).not.toHaveBeenCalled();
});
it("Beta viewer читает документы, но загрузка заблокирована без ложного сообщения об исчерпанной квоте", async () => {
  betaSpaces("viewer");
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [{ ...teamDocument, can_delete: true }],
    total: 1,
    next_cursor: null,
  });
  mount(teamLibrary);
  await screen.findByRole("button", { name: teamDocument.filename });
  expect(
    screen.getByRole("button", { name: "Загрузить документ" }),
  ).toBeDisabled();
  expect(screen.getByText(/Роль «Читатель»/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: `Удалить ${teamDocument.filename}` }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(/Лимит пространства исчерпан/),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Чаты", exact: true }),
  );
  expect(
    await screen.findByRole("button", { name: "Новый чат" }),
  ).toBeEnabled();
});
it("Beta переключение из библиотеки очищает фильтры и отменяет запросы предыдущего пространства", async () => {
  betaSpaces();
  mount(library);
  await screen.findByText("Здесь будут ваши документы");
  await userEvent.type(
    screen.getByLabelText("Название", { exact: true }),
    "Личный поиск",
  );
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];
  await userEvent.selectOptions(
    screen.getByLabelText("Рабочее пространство"),
    team.id,
  );
  await screen.findByRole("button", { name: teamDocument.filename });
  expect(signal?.aborted).toBe(true);
  expect(screen.getByLabelText("Название", { exact: true })).toHaveValue("");
  expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
    team.id,
    expect.not.objectContaining({ q: "Личный поиск" }),
    expect.any(AbortSignal),
  );
});
it("Beta поздний список прежнего пространства не появляется после переключения", async () => {
  betaSpaces();
  const pending = pendingValue<DocumentPage>();
  vi.mocked(documentsApi.listDocuments).mockReturnValueOnce(pending.promise);
  mount(library);
  await waitFor(() =>
    expect(documentsApi.listDocuments).toHaveBeenCalledOnce(),
  );
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];
  await userEvent.selectOptions(
    screen.getByLabelText("Рабочее пространство"),
    team.id,
  );
  await screen.findByRole("button", { name: teamDocument.filename });
  await act(async () =>
    pending.resolve({
      items: [
        { ...documentFixture, filename: "Секрет старого пространства.txt" },
      ],
      total: 1,
      next_cursor: null,
    }),
  );
  expect(signal?.aborted).toBe(true);
  expect(
    screen.queryByText("Секрет старого пространства.txt"),
  ).not.toBeInTheDocument();
});
it("Beta pending_deletion показывает срок, но не открывает содержимое даже владельцу", async () => {
  betaSpaces("owner");
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...team,
    my_role: "owner",
    status: "pending_deletion",
    delete_after: "2027-01-01T10:00:00Z",
  });
  mount(teamLibrary);
  expect(
    await screen.findByRole("heading", {
      name: "Настройки пространства",
    }),
  ).toBeInTheDocument();
  expect(screen.getByText(/Содержимое недоступно/)).toHaveTextContent(
    "Удаление запланировано",
  );
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();
  expect(chatsApi.listChats).not.toHaveBeenCalled();
});
it("Beta потеря доступа по фокусу очищает прежние данные и возвращает в доступное пространство", async () => {
  betaSpaces();
  mount(teamLibrary);
  await screen.findByRole("button", { name: teamDocument.filename });
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];
  vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
    new ApiRequestError(404, "workspace_not_found"),
  );
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  act(() => window.dispatchEvent(new Event("focus")));
  await screen.findByText("Здесь будут ваши документы");
  expect(signal?.aborted).toBe(true);
  expect(screen.getByTestId("pathname")).toHaveTextContent(library);
  expect(screen.queryByText(teamDocument.filename)).not.toBeInTheDocument();
});
it("Beta смена роли во время работы отменяет старые запросы и блокирует загрузку", async () => {
  betaSpaces();
  mount(teamLibrary);
  await screen.findByRole("button", { name: teamDocument.filename });
  expect(
    screen.getByRole("button", { name: "Загрузить документ" }),
  ).toBeEnabled();
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...team,
    my_role: "viewer",
    version: 2,
  });
  act(() => window.dispatchEvent(new Event("focus")));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Загрузить документ" }),
    ).toBeDisabled(),
  );
  expect(signal?.aborted).toBe(true);
  expect(screen.getByText(/Роль «Читатель»/)).toBeInTheDocument();
});

it("Beta workspace_not_found от запроса содержимого сразу закрывает старое пространство", async () => {
  betaSpaces();
  mount(teamLibrary);
  await screen.findByRole("button", { name: teamDocument.filename });
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  vi.mocked(fetch).mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        error: {
          code: "workspace_not_found",
          message: "Пространство недоступно.",
          details: {},
          request_id: "request-test",
        },
      }),
      { status: 404, headers: { "Content-Type": "application/json" } },
    ),
  );
  await act(async () => {
    await expect(
      request(`/v1/workspaces/${team.id}/documents`),
    ).rejects.toMatchObject({ status: 404 });
  });
  await screen.findByText("Здесь будут ваши документы");
  expect(signal?.aborted).toBe(true);
  expect(screen.queryByText(teamDocument.filename)).not.toBeInTheDocument();
  expect(screen.getByTestId("pathname")).toHaveTextContent(library);
});
