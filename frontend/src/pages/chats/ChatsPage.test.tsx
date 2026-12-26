vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
import { foldersApi } from "../../api/folders";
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
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import workspaceFixture from "../../../../qa/contracts/fixtures/workspace.json";
import chatFixture from "../../../../qa/contracts/fixtures/chat.json";
import exchange from "../../../../qa/contracts/fixtures/message_exchange.json";
import { authApi } from "../../api/auth";
import { chatsApi } from "../../api/chats";
import { messagesApi } from "../../api/messages";
import { workspacesApi } from "../../api/workspaces";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { notifySessionExpired } from "../../api/session-events";
import { AuthProvider } from "../../auth/AuthProvider";
import { RequireAuth } from "../../auth/AuthGuards";
import type { Chat } from "../../types/api-v1";
import { ChatsPage } from "./ChatsPage";
import documentFixture from "../../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "../../api/documents";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), logout: vi.fn() },
}));
vi.mock("../../api/chats", () => ({
  chatsApi: {
    getChat: vi.fn(),
    listChats: vi.fn(),
    createChat: vi.fn(),
    updateChat: vi.fn(),
    deleteChat: vi.fn(),
  },
}));
vi.mock("../../api/messages", () => ({
  messagesApi: {
    createMessage: vi.fn(),
    listMessages: vi.fn(),
    getSource: vi.fn(),
  },
}));
vi.mock("../../api/workspaces", () => ({
  workspacesApi: { listWorkspaces: vi.fn(), getWorkspace: vi.fn() },
}));
vi.mock("../../api/documents", () => ({
  documentsApi: {
    listDocuments: vi.fn(),
    getDocument: vi.fn(),
  },
}));

const chat = chatFixture as Chat;
const path = `/w/${chat.workspace_id}/chats/${chat.id}`;

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function Location() {
  return <p data-testid="location">{useLocation().pathname}</p>;
}

function NavigationControls() {
  const navigate = useNavigate();
  return (
    <>
      <button
        onClick={() =>
          navigate(
            `/w/${chat.workspace_id}/chats/cccccccc-cccc-4ccc-8ccc-cccccccccccc`,
          )
        }
      >
        Другой чат
      </button>
      <button onClick={() => navigate(path)}>Исходный чат</button>
    </>
  );
}

function mount(withNavigation = false) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <Routes>
          <Route element={<RequireAuth />}>
            <Route path="/w/:workspaceId/chats" element={<ChatsPage />} />
            <Route
              path="/w/:workspaceId/chats/:chatId"
              element={<ChatsPage />}
            />
            <Route
              path="/w/:workspaceId/library"
              element={<h1>Библиотека</h1>}
            />
          </Route>
          <Route path="/login" element={<h1>Вход</h1>} />
        </Routes>
        <Location />
        {withNavigation && <NavigationControls />}
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function loaded() {
  await screen.findByRole("heading", { name: chat.title }, { timeout: 5000 });
}

async function sidebar() {
  return screen.findByRole("region", { name: "Список чатов" });
}

async function actionButton(name: string, title?: string) {
  const panel = await sidebar();
  const link = title
    ? await within(panel).findByRole("link", { name: title, exact: true })
    : await within(panel).findByRole(
        "link",
        { current: "page" },
        { timeout: 5000 },
      );
  const row = link.closest("li")!;
  const menu = row.querySelector("details")!;
  const summary = menu.querySelector("summary")!;
  if (!menu.open && summary.getAttribute("aria-disabled") !== "true")
    await userEvent.click(summary);
  return within(row).getByRole("button", { name, exact: true, hidden: true });
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [documentFixture],
    total: 1,
    next_cursor: null,
  });
  vi.mocked(documentsApi.getDocument).mockResolvedValue(documentFixture);
  vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
  vi.mocked(authApi.logout).mockResolvedValue();
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspaceFixture);
  vi.mocked(chatsApi.getChat).mockResolvedValue(chat);
  vi.mocked(chatsApi.listChats).mockResolvedValue({
    items: [chat],
    next_cursor: null,
  });
  vi.mocked(chatsApi.createChat).mockResolvedValue({
    ...chat,
    id: "88888888-8888-4888-8888-888888888888",
    title: "Новый чат",
    title_source: "default",
  });
  vi.mocked(chatsApi.deleteChat).mockResolvedValue();
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [exchange.user_message, exchange.assistant_message],
    next_cursor: null,
  });
});

afterEach(cleanup);

it("открывает чат по адресу и читает его серверную историю", async () => {
  mount();
  await loaded();

  expect(
    await screen.findByText(exchange.assistant_message.content),
  ).toBeInTheDocument();
  expect(chatsApi.getChat).toHaveBeenCalledWith(
    chat.workspace_id,
    chat.id,
    expect.any(AbortSignal),
  );
  expect(chatsApi.listChats).toHaveBeenCalled();
});

it("постоянный список не закрывается Escape, вкладка Чаты открывает отдельный раздел", async () => {
  mount();
  await loaded();
  const panel = await sidebar();
  expect(
    await within(panel).findByRole("link", { name: chat.title }),
  ).toHaveAttribute("href", path);
  await userEvent.keyboard("{Escape}");
  expect(panel).toBeInTheDocument();
  const tab = screen.getByRole("button", { name: "Чаты", exact: true });
  expect(tab).toHaveAttribute("aria-current", "page");
  await userEvent.click(tab);
  await screen.findByRole("heading", { name: "Ваши чаты" });
  expect(screen.getByTestId("location")).toHaveTextContent(
    `/w/${chat.workspace_id}/chats`,
  );
  expect(
    screen.queryByRole("textbox", { name: "Вопрос" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("region", { name: "Список чатов" }),
  ).toBeInTheDocument();
});

it("поиск и архив передаются серверу; следующая страница использует курсор", async () => {
  vi.mocked(chatsApi.listChats).mockResolvedValue({
    items: [chat],
    next_cursor: "older",
  });

  mount();
  await loaded();
  const panel = await sidebar();
  await within(panel).findByRole("link", { name: chat.title });

  await userEvent.click(
    within(panel).getByRole("button", { name: "Показать ещё" }),
  );

  await waitFor(() =>
    expect(chatsApi.listChats).toHaveBeenLastCalledWith(
      chat.workspace_id,
      expect.objectContaining({ cursor: "older" }),
      expect.any(AbortSignal),
    ),
  );

  await userEvent.click(within(panel).getByLabelText("Фильтры чатов"));
  await userEvent.selectOptions(
    within(panel).getByLabelText("Статус чатов"),
    "archived",
  );
  await userEvent.type(
    within(panel).getByLabelText("Поиск чатов"),
    "  аренда  ",
  );
  await userEvent.click(within(panel).getByRole("button", { name: "Найти" }));

  await waitFor(() =>
    expect(chatsApi.listChats).toHaveBeenLastCalledWith(
      chat.workspace_id,
      expect.objectContaining({ status: "archived", q: "аренда" }),
      expect.any(AbortSignal),
    ),
  );
});

it("создание не подставляет локальный заголовок и не дублирует POST", async () => {
  const pending = deferred<Chat>();
  vi.mocked(chatsApi.createChat).mockReturnValueOnce(pending.promise);

  mount();
  await loaded();
  const panel = await sidebar();

  await userEvent.dblClick(
    within(panel).getByRole("button", { name: "Новый чат" }),
  );

  expect(chatsApi.createChat).toHaveBeenCalledTimes(1);
  expect(chatsApi.createChat).toHaveBeenCalledWith(
    chat.workspace_id,
    {},
    expect.any(AbortSignal),
  );

  const next = {
    ...chat,
    id: "88888888-8888-4888-8888-888888888888",
    title: "Серверное название",
  };

  vi.mocked(chatsApi.getChat).mockResolvedValue(next);
  await act(async () => pending.resolve(next));
  await screen.findByRole("heading", { name: next.title });

  expect(screen.getByTestId("location")).toHaveTextContent(next.id);
});

it("переименование отправляет исходную версию и показывает title из PATCH", async () => {
  vi.mocked(chatsApi.updateChat).mockResolvedValue({
    ...chat,
    title: "Название сервера",
    title_source: "user",
    version: 2,
  });

  mount();
  await loaded();

  await userEvent.click(await actionButton("Переименовать"));
  await userEvent.clear(screen.getByLabelText("Название чата"));
  await userEvent.type(screen.getByLabelText("Название чата"), "  Мой чат  ");
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );

  await screen.findByRole("heading", { name: "Название сервера" });

  expect(chatsApi.updateChat).toHaveBeenCalledWith(
    chat.workspace_id,
    chat.id,
    { version: 1, title: "Мой чат" },
    expect.any(AbortSignal),
  );
});

it("пустое и слишком длинное имя не отправляются", async () => {
  mount();
  await loaded();

  await userEvent.click(await actionButton("Переименовать"));

  const input = screen.getByLabelText("Название чата");
  fireEvent.change(input, { target: { value: "   " } });

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent("от 1 до 120");

  fireEvent.change(input, { target: { value: "я".repeat(121) } });

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );

  expect(chatsApi.updateChat).not.toHaveBeenCalled();
});

it("409 перечитывает версию без автоматического повторного PATCH", async () => {
  vi.mocked(chatsApi.updateChat).mockRejectedValue(
    new ApiRequestError(
      409,
      "version_conflict",
      "Чат изменён в другой вкладке.",
      { code: "version_conflict" },
    ),
  );

  mount();
  await loaded();

  vi.mocked(chatsApi.getChat).mockResolvedValue({
    ...chat,
    title: "Из другой вкладки",
    version: 2,
  });

  await userEvent.click(await actionButton("В архив"));
  await screen.findByRole("heading", { name: "Из другой вкладки" });

  expect(chatsApi.updateChat).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("alert")).toHaveTextContent("в другой вкладке");
});

it("архивирование и возврат используют новые серверные версии", async () => {
  vi.mocked(chatsApi.updateChat)
    .mockResolvedValueOnce({ ...chat, status: "archived", version: 2 })
    .mockResolvedValueOnce({ ...chat, version: 3 });

  mount();
  await loaded();
  await userEvent.click(await actionButton("В архив"));
  await screen.findByText("Чат в архиве. Доступно только чтение.");

  await userEvent.dblClick(screen.getByRole("heading", { name: chat.title }));
  expect(screen.queryByLabelText("Название чата")).not.toBeInTheDocument();
  expect(await actionButton("Переименовать")).toBeDisabled();
  expect(await actionButton("Удалить чат")).toBeEnabled();

  await userEvent.click(await actionButton("Вернуть из архива"));

  await waitFor(() =>
    expect(chatsApi.updateChat).toHaveBeenLastCalledWith(
      chat.workspace_id,
      chat.id,
      { version: 2, status: "active" },
      expect.any(AbortSignal),
    ),
  );
});

it("удаление требует подтверждения и возвращает к списку чатов", async () => {
  mount();
  await loaded();

  await userEvent.click(await actionButton("Удалить чат"));
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();

  await userEvent.click(
    screen.getByRole("button", { name: "Отмена", exact: true }),
  );
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();

  await userEvent.click(await actionButton("Удалить чат"));
  await userEvent.click(
    screen.getByRole("button", { name: "Удалить", exact: true }),
  );

  await screen.findByRole("heading", { name: "Ваши чаты" });
  expect(chatsApi.deleteChat).toHaveBeenCalledTimes(1);
});

it("сетевая ошибка PATCH сохраняет диалог и позволяет явный повтор", async () => {
  vi.mocked(chatsApi.updateChat)
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce({ ...chat, title: "После повтора", version: 2 });

  mount();
  await loaded();

  await userEvent.click(await actionButton("Переименовать"));
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Не удалось связаться",
  );

  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );
  await screen.findByRole("heading", { name: "После повтора" });
});

it("возврат во время PATCH не отменяет его и откладывает GET", async () => {
  const pending = deferred<Chat>();
  vi.mocked(chatsApi.updateChat).mockReturnValueOnce(pending.promise);

  mount();
  await loaded();
  await userEvent.click(await actionButton("В архив"));

  const signal = vi.mocked(chatsApi.updateChat).mock.calls[0][3];

  fireEvent.focus(window);

  expect(chatsApi.getChat).toHaveBeenCalledTimes(1);
  expect(signal?.aborted).toBe(false);

  vi.mocked(chatsApi.getChat).mockResolvedValue({
    ...chat,
    status: "archived",
    version: 2,
  });

  await act(async () =>
    pending.resolve({ ...chat, status: "archived", version: 2 }),
  );

  await waitFor(() => expect(chatsApi.getChat).toHaveBeenCalledTimes(2));
});

it.each([403, 404])(
  "HTTP %s метаданных не оставляет заголовок и сообщения",
  async (status) => {
    mount();
    await loaded();
    await screen.findByText(exchange.assistant_message.content);

    vi.mocked(chatsApi.getChat).mockRejectedValue(
      new ApiRequestError(status, "Недоступно", "Чат недоступен."),
    );

    fireEvent.focus(window);
    await screen.findByRole("heading", { name: "Чат недоступен" });

    expect(
      screen.queryByRole("heading", { name: chat.title }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(exchange.assistant_message.content),
    ).not.toBeInTheDocument();
  },
);

it("архивное пространство блокирует изменение и создание, но разрешает удаление своего чата", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...workspaceFixture,
    status: "archived",
  });

  mount();
  await loaded();

  expect(await actionButton("В архив")).toBeDisabled();
  expect(await actionButton("Удалить чат")).toBeEnabled();

  const panel = await sidebar();
  expect(
    within(panel).getByRole("button", { name: "Новый чат" }),
  ).toBeDisabled();
});

it("истечение сессии отменяет незавершённое создание и не принимает его результат", async () => {
  const pending = deferred<Chat>();
  vi.mocked(chatsApi.createChat).mockReturnValueOnce(pending.promise);

  mount();
  await loaded();
  const panel = await sidebar();

  await userEvent.click(
    within(panel).getByRole("button", { name: "Новый чат" }),
  );

  const signal = vi.mocked(chatsApi.createChat).mock.calls[0][2];

  act(() => notifySessionExpired());
  await screen.findByRole("heading", { name: "Вход" });

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(chat));
  expect(screen.getByTestId("location")).toHaveTextContent("/login");
});

it("ошибка создания видна внутри открытого списка и не повторяет POST сама", async () => {
  vi.mocked(chatsApi.createChat).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount();
  await loaded();
  const panel = await sidebar();

  await userEvent.click(
    within(panel).getByRole("button", { name: "Новый чат" }),
  );

  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "Не удалось связаться",
  );
  expect(chatsApi.createChat).toHaveBeenCalledTimes(1);
  expect(
    within(panel).getByRole("button", { name: "Новый чат" }),
  ).toBeEnabled();
});

it("переход в другой чат сбрасывает явный выбор документов", async () => {
  mount(true);
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("checkbox", { name: documentFixture.filename }),
  );

  expect(
    screen.getByRole("button", {
      name: "Область поиска: Выбрано файлов: 1",
    }),
  ).toBeInTheDocument();

  await userEvent.keyboard("{Escape}");
  const panel = await sidebar();

  const next = {
    ...chat,
    id: "88888888-8888-4888-8888-888888888888",
    title: "Другой чат",
  };

  vi.mocked(chatsApi.getChat).mockResolvedValue(next);

  await userEvent.click(
    within(panel).getByRole("button", { name: "Новый чат" }),
  );
  await screen.findByRole("heading", { name: next.title });

  expect(
    screen.getByRole("button", {
      name: "Область поиска: Документы не выбраны",
    }),
  ).toBeInTheDocument();

  const checksBeforeReturn = vi.mocked(documentsApi.getDocument).mock.calls
    .length;
  vi.mocked(chatsApi.getChat).mockResolvedValue(chat);
  await userEvent.click(
    screen.getByRole("button", { name: "Исходный чат", exact: true }),
  );
  await loaded();
  await screen.findByRole("button", {
    name: "Область поиска: Выбрано файлов: 1",
  });
  await waitFor(() =>
    expect(
      vi.mocked(documentsApi.getDocument).mock.calls.length,
    ).toBeGreaterThan(checksBeforeReturn),
  );
  expect(documentsApi.getDocument).toHaveBeenLastCalledWith(
    chat.workspace_id,
    documentFixture.id,
    expect.any(AbortSignal),
  );
});

it("отправляет вопрос, сразу очищает поле и показывает серверные сообщения без дублей", async () => {
  const pending = deferred<import("../../types/api-v1").MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  mount();
  await loaded();
  await screen.findByText("В этом чате пока нет сообщений.");
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  await userEvent.type(input, exchange.user_message.content);
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  expect(input).toHaveValue("");
  expect(input).toBeDisabled();
  expect(screen.getAllByText(exchange.user_message.content)).toHaveLength(1);
  const request = vi.mocked(messagesApi.createMessage).mock.calls[0][2];
  const user = {
    ...exchange.user_message,
    client_message_id: request.client_message_id,
  };
  vi.mocked(messagesApi.listMessages).mockResolvedValueOnce({
    items: [user],
    next_cursor: null,
  });
  fireEvent.focus(window);
  await waitFor(() =>
    expect(messagesApi.listMessages).toHaveBeenCalledTimes(2),
  );
  await waitFor(() =>
    expect(
      document.querySelector(`[data-message-id="${user.id}"]`),
    ).toHaveTextContent(user.content),
  );
  expect(screen.getAllByText(user.content)).toHaveLength(1);
  await act(async () =>
    pending.resolve({
      ...exchange,
      user_message: user,
      chat,
    } as import("../../types/api-v1").MessageExchange),
  );
  await screen.findByText(exchange.assistant_message.content);
  expect(screen.getAllByLabelText("Ваш вопрос")).toHaveLength(1);
  expect(screen.getAllByLabelText("Ответ FinDocs")).toHaveLength(1);
  expect(messagesApi.createMessage).toHaveBeenCalledWith(
    chat.workspace_id,
    chat.id,
    expect.objectContaining({
      scope: { type: "workspace" },
      use_history: true,
    }),
    expect.any(AbortSignal),
  );
});

it("запоздавший GET не возвращает generating=true после завершения POST", async () => {
  const posted = deferred<import("../../types/api-v1").MessageExchange>();
  const old = deferred<Chat>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(posted.promise);
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  mount();
  await loaded();
  await screen.findByText("В этом чате пока нет сообщений.");
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    exchange.user_message.content,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  vi.mocked(chatsApi.getChat).mockReturnValueOnce(old.promise);
  fireEvent.focus(window);
  await act(async () =>
    posted.resolve({
      ...exchange,
      chat,
    } as import("../../types/api-v1").MessageExchange),
  );
  await act(async () => old.resolve({ ...chat, generating: true }));
  await waitFor(() => expect(chatsApi.getChat).toHaveBeenCalledTimes(3));
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeEnabled(),
  );
  expect(screen.queryByText("В чате готовится ответ.")).not.toBeInTheDocument();
});
it("отказ в доступе во время POST не позволяет позднему ответу открыть чат заново", async () => {
  const posted = deferred<import("../../types/api-v1").MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(posted.promise);
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  mount();
  await loaded();
  await screen.findByText("В этом чате пока нет сообщений.");
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    exchange.user_message.content,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  vi.mocked(chatsApi.getChat).mockRejectedValue(
    new ApiRequestError(403, "Нет доступа"),
  );
  fireEvent.focus(window);
  await screen.findByRole("heading", { name: "Чат недоступен" });
  await act(async () =>
    posted.resolve({
      ...exchange,
      chat,
    } as import("../../types/api-v1").MessageExchange),
  );
  expect(
    screen.getByRole("heading", { name: "Чат недоступен" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(exchange.assistant_message.content),
  ).not.toBeInTheDocument();
});

it("после сбоя POST перечитывает pending с сервера и повторяет прежний ключ", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce({ items: [], next_cursor: null })
    .mockResolvedValue({
      items: [
        exchange.user_message,
        {
          ...exchange.assistant_message,
          generation_status: "pending",
          status: null,
          content: "",
          sources: [],
        },
      ],
      next_cursor: null,
    } as import("../../types/api-v1").MessagePage);
  vi.mocked(messagesApi.createMessage)
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce({
      ...exchange,
      chat,
    } as import("../../types/api-v1").MessageExchange);
  mount();
  await loaded();
  await screen.findByText("В этом чате пока нет сообщений.");
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    exchange.user_message.content,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await screen.findByText("Готовим ответ…");
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Повторить отправку" }),
    ).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Повторить отправку" }),
  );
  await screen.findByText(exchange.assistant_message.content);
  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2],
  );
  expect(screen.getAllByLabelText("Ваш вопрос")).toHaveLength(1);
});

it("pending в истории блокирует новый вопрос даже при устаревшем generating=false", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [
      exchange.user_message,
      {
        ...exchange.assistant_message,
        generation_status: "pending",
        status: null,
        content: "",
        sources: [],
      },
    ],
    next_cursor: null,
  } as import("../../types/api-v1").MessagePage);
  mount();
  await loaded();
  await screen.findByText("Готовим ответ…");
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeDisabled();
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
});

it("сбой обновления после сетевой ошибки не прячет кнопку безопасного повтора", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce({ items: [], next_cursor: null })
    .mockRejectedValue(new ApiNetworkError(new TypeError()));
  vi.mocked(messagesApi.createMessage)
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce({
      ...exchange,
      chat,
    } as import("../../types/api-v1").MessageExchange);
  mount();
  await loaded();
  await screen.findByText("В этом чате пока нет сообщений.");
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  vi.mocked(chatsApi.getChat).mockRejectedValue(
    new ApiNetworkError(new TypeError()),
  );
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    exchange.user_message.content,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Повторить отправку" }),
    ).toBeEnabled(),
  );
  expect(screen.getByRole("heading", { name: chat.title })).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Повторить отправку" }),
  );
  await screen.findByText(exchange.assistant_message.content);
  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2],
  );
});

it("обновление истории снимает устаревший generating и разрешает новый вопрос", async () => {
  const pending = {
    ...exchange.assistant_message,
    generation_status: "pending" as const,
    status: null,
    content: "",
    sources: [],
    error: null,
  };
  vi.mocked(chatsApi.getChat)
    .mockResolvedValueOnce({ ...chat, generating: true })
    .mockResolvedValue({ ...chat, generating: false });
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce({
      items: [exchange.user_message, pending],
      next_cursor: null,
    })
    .mockResolvedValue({
      items: [exchange.user_message, exchange.assistant_message],
      next_cursor: null,
    });
  mount();
  await loaded();
  await screen.findByText("Готовим ответ…");
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeDisabled();
  await userEvent.click(
    screen.getByRole("button", { name: "Обновить историю" }),
  );
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeEnabled(),
  );
  expect(chatsApi.getChat).toHaveBeenCalledTimes(2);
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Новый вопрос",
  );
  expect(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  ).toBeEnabled();
});

it.each(["pending", "failed"] as const)(
  "после возвращения в чат повторяет %s с исходным fingerprint на границе страниц",
  async (generation_status) => {
    const answer = {
      ...exchange.assistant_message,
      generation_status,
      status: null,
      content: "",
      sources: [],
      error:
        generation_status === "failed"
          ? { code: "llm_timeout" as const, message: "Таймаут" }
          : null,
    };
    vi.mocked(messagesApi.listMessages).mockImplementation(
      async (_ws, _chat, params) =>
        params?.cursor
          ? { items: [exchange.user_message], next_cursor: null }
          : { items: [answer], next_cursor: "older-question" },
    );
    vi.mocked(messagesApi.createMessage).mockResolvedValue({
      ...exchange,
      chat: { ...chat, generating: false },
    });
    const first = mount();
    await loaded();
    await screen.findByText(exchange.user_message.content);
    expect(messagesApi.createMessage).not.toHaveBeenCalled();
    first.unmount();
    mount();
    await loaded();
    await screen.findByText(exchange.user_message.content);
    const button = await screen.findByRole("button", {
      name:
        generation_status === "pending"
          ? "Проверить ответ"
          : "Повторить отправку",
    });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    await screen.findByText(exchange.assistant_message.content);
    expect(messagesApi.createMessage).toHaveBeenCalledExactlyOnceWith(
      chat.workspace_id,
      chat.id,
      {
        client_message_id: exchange.user_message.client_message_id,
        question: exchange.user_message.content,
        scope: exchange.user_message.scope,
        use_history: exchange.user_message.use_history,
      },
      expect.any(AbortSignal),
    );
    expect(screen.getAllByLabelText("Ваш вопрос")).toHaveLength(1);
    expect(screen.getAllByLabelText("Ответ FinDocs")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: "Повторить отправку" }),
    ).not.toBeInTheDocument();
  },
);

it("completed в истории не предлагает повторную генерацию", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValue({
    items: [exchange.user_message, exchange.assistant_message],
    next_cursor: null,
  });
  mount();
  await screen.findByText(exchange.assistant_message.content);
  expect(
    screen.queryByRole("button", {
      name: /Повторить отправку|Проверить ответ/,
    }),
  ).not.toBeInTheDocument();
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
});

it("частичная потеря документов при закрытом селекторе видна и блокирует отправку до подтверждения", async () => {
  vi.mocked(messagesApi.createMessage).mockResolvedValue(exchange);
  const second = {
    ...documentFixture,
    id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    filename: "second.txt",
  };
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [documentFixture, second],
    total: 2,
    next_cursor: null,
  });
  vi.mocked(documentsApi.getDocument).mockImplementation(async (_ws, id) =>
    id === second.id ? second : documentFixture,
  );
  mount();
  await loaded();
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("checkbox", { name: documentFixture.filename }),
  );
  await userEvent.click(
    screen.getByRole("checkbox", { name: second.filename }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Вопрос по двум файлам",
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Отправить вопрос" }),
    ).toBeEnabled(),
  );
  vi.mocked(documentsApi.getDocument).mockImplementation(async (_ws, id) => {
    if (id === documentFixture.id)
      throw new ApiRequestError(404, "Нет доступа", undefined, {
        code: "document_not_found",
      });
    return second;
  });
  fireEvent.focus(window);
  await screen.findByText(/Часть выбранных файлов недоступна/);
  expect(
    screen.queryByRole("group", { name: "Документы для вопроса" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: /Область поиска: Выбрано файлов: 2/ }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  ).toBeDisabled();
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Вопрос" }), {
    key: "Enter",
  });
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Убрать недоступные файлы" }),
    ).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Убрать недоступные файлы" }),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Отправить вопрос" }),
    ).toBeEnabled(),
  );
  expect(
    screen.getByRole("button", { name: /Область поиска: Выбрано файлов: 1/ }),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  expect(vi.mocked(messagesApi.createMessage).mock.calls[0][2].scope).toEqual({
    type: "documents",
    document_ids: [second.id],
  });
  await screen.findByText(exchange.assistant_message.content);
});

it("редактирование запроса не делает недоступный исходный документ допустимым", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  mount();
  await loaded();
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("checkbox", { name: documentFixture.filename }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Исходный вопрос",
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Отправить вопрос" }),
    ).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await screen.findByRole("button", { name: "Изменить вопрос" });
  vi.mocked(documentsApi.getDocument).mockResolvedValue({
    ...documentFixture,
    status: "error",
  });
  fireEvent.focus(window);
  await screen.findByText(/Часть выбранных файлов недоступна/);
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Изменить вопрос" }),
    ).toBeEnabled(),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Изменить вопрос" }),
  );
  await screen.findByText(/Часть выбранных файлов недоступна/);
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toHaveValue(
    "Исходный вопрос",
  );
  expect(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  ).toBeDisabled();
  expect(messagesApi.createMessage).toHaveBeenCalledTimes(1);
});

it("переход в другой чат удаляет прежнее состояние, а возврат восстанавливает ключ из истории", async () => {
  const answer = {
    ...exchange.assistant_message,
    generation_status: "failed" as const,
    status: null,
    content: "",
    sources: [],
    error: { code: "llm_timeout" as const, message: "Таймаут" },
  };
  vi.mocked(chatsApi.getChat).mockImplementation(async (_ws, id) => ({
    ...chat,
    id,
    title: id === chat.id ? chat.title : "Другой разговор",
  }));
  vi.mocked(messagesApi.listMessages).mockImplementation(async (_ws, id) => ({
    items: id === chat.id ? [exchange.user_message, answer] : [],
    next_cursor: null,
  }));
  vi.mocked(messagesApi.createMessage).mockResolvedValue(exchange);
  const storage = vi.spyOn(Storage.prototype, "setItem");
  mount(true);
  await screen.findByText(exchange.user_message.content);
  await userEvent.click(
    screen.getByRole("button", { name: "Другой чат", exact: true }),
  );
  await screen.findByRole("heading", { name: "Другой разговор" });
  await screen.findByText("В этом чате пока нет сообщений.");
  expect(
    screen.queryByText(exchange.user_message.content),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Повторить отправку" }),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Исходный чат", exact: true }),
  );
  await screen.findByText(exchange.user_message.content);
  const retry = await screen.findByRole("button", {
    name: "Повторить отправку",
  });
  await waitFor(() => expect(retry).toBeEnabled());
  await userEvent.click(retry);
  await screen.findByText(exchange.assistant_message.content);
  expect(messagesApi.createMessage).toHaveBeenCalledTimes(1);
  expect(vi.mocked(messagesApi.createMessage).mock.calls[0][2]).toEqual({
    client_message_id: exchange.user_message.client_message_id,
    question: exchange.user_message.content,
    scope: exchange.user_message.scope,
    use_history: exchange.user_message.use_history,
  });
  expect(storage).not.toHaveBeenCalled();
  storage.mockRestore();
});

it("переход между списком и разговором сохраняет поиск и выбранный фильтр списка", async () => {
  mount();
  await loaded();
  const panel = await sidebar();
  await within(panel).findByRole("link", { name: chat.title });
  await userEvent.click(within(panel).getByLabelText("Фильтры чатов"));
  await userEvent.selectOptions(
    within(panel).getByLabelText("Статус чатов"),
    "archived",
  );
  await userEvent.type(within(panel).getByLabelText("Поиск чатов"), "аренда");
  await userEvent.click(within(panel).getByRole("button", { name: "Найти" }));
  await within(panel).findByRole("link", { name: chat.title });
  await userEvent.click(
    screen.getByRole("button", { name: "Чаты", exact: true }),
  );
  await screen.findByRole("heading", { name: "Ваши чаты" });
  expect(screen.getByLabelText("Поиск чатов")).toHaveValue("аренда");
  expect(screen.getByLabelText("Статус чатов")).toHaveValue("archived");
  await userEvent.click(screen.getByRole("link", { name: chat.title }));
  await loaded();
  expect(screen.getByLabelText("Поиск чатов")).toHaveValue("аренда");
  expect(screen.getByLabelText("Статус чатов")).toHaveValue("archived");
});

function anotherChat(): Chat {
  return {
    ...chat,
    id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    title: "Другой разговор",
  };
}

it("компактная шапка списка содержит плюс, поиск и скрытый фильтр статуса", async () => {
  mount();
  await loaded();
  const panel = await sidebar();
  expect(
    within(panel).getByRole("button", { name: "Новый чат" }),
  ).toHaveAttribute("title", "Новый чат");
  expect(within(panel).getByLabelText("Поиск чатов")).toBeVisible();
  const filter = within(panel).getByLabelText("Фильтры чатов");
  expect(filter.closest("details")).not.toHaveAttribute("open");
  await userEvent.click(filter);
  expect(within(panel).getByLabelText("Статус чатов")).toBeVisible();
  await userEvent.keyboard("{Escape}");
  expect(filter.closest("details")).not.toHaveAttribute("open");
  const row = panel.querySelector('a[aria-current="page"]')!.closest("li")!;
  expect(within(row).getByText("Переименовать")).not.toBeVisible();
  expect(await actionButton("Переименовать")).toBeVisible();
  await userEvent.keyboard("{Escape}");
  expect(within(row).getByText("Переименовать")).not.toBeVisible();
});

it("сворачивание панели сохраняет поиск, область поиска и набранный вопрос", async () => {
  mount();
  await loaded();
  await screen.findByText(exchange.assistant_message.content);
  const panel = await sidebar();
  await userEvent.type(within(panel).getByLabelText("Поиск чатов"), "аренда");
  await userEvent.click(within(panel).getByRole("button", { name: "Найти" }));
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );
  await userEvent.keyboard("{Escape}");
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Мой черновик",
  );
  const reads = vi.mocked(messagesApi.listMessages).mock.calls.length;
  await userEvent.click(
    screen.getByRole("button", { name: "Свернуть панель чатов" }),
  );
  expect(panel).not.toBeVisible();
  expect(
    within(screen.getByRole("region", { name: "Выбранный чат" })).getByRole(
      "button",
      { name: "Новый чат" },
    ),
  ).toBeVisible();
  expect(within(panel).getByLabelText("Поиск чатов")).not.toBeVisible();
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toHaveValue(
    "Мой черновик",
  );
  expect(
    screen.getByRole("button", {
      name: "Область поиска: Все документы пространства",
    }),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Развернуть панель чатов" }),
  );
  expect(within(panel).getByLabelText("Поиск чатов")).toHaveValue("аренда");
  expect(messagesApi.listMessages).toHaveBeenCalledTimes(reads);
});

it("переименование другого чата не меняет открытую переписку и её черновик", async () => {
  let other = anotherChat();
  vi.mocked(chatsApi.listChats).mockImplementation(async () => ({
    items: [chat, other],
    next_cursor: null,
  }));
  vi.mocked(chatsApi.updateChat).mockImplementation(async (_ws, id, patch) => {
    expect(id).toBe(other.id);
    other = { ...other, title: patch.title!, version: 2 };
    return other;
  });
  mount();
  await loaded();
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeEnabled(),
  );
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Не терять черновик",
  );
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toHaveValue(
    "Не терять черновик",
  );
  await userEvent.click(await actionButton("Переименовать", other.title));
  expect(screen.getByLabelText("Название чата")).toHaveValue(other.title);
  await userEvent.clear(screen.getByLabelText("Название чата"));
  await userEvent.type(
    screen.getByLabelText("Название чата"),
    "Новое имя другого",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );
  await screen.findByRole("link", { name: "Новое имя другого" });
  expect(chatsApi.updateChat).toHaveBeenCalledWith(
    chat.workspace_id,
    other.id,
    { title: "Новое имя другого", version: 1 },
    expect.any(AbortSignal),
  );
  expect(screen.getByTestId("location")).toHaveTextContent(path);
  expect(screen.getByRole("heading", { name: chat.title })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toHaveValue(
    "Не терять черновик",
  );
  expect(chatsApi.getChat).toHaveBeenCalledTimes(1);
});

it("архивирование другого чата обновляет список и сохраняет выбранный разговор", async () => {
  let other = anotherChat();
  vi.mocked(chatsApi.listChats).mockImplementation(async () => ({
    items: other.status === "active" ? [chat, other] : [chat],
    next_cursor: null,
  }));
  vi.mocked(chatsApi.updateChat).mockImplementation(async () => {
    other = { ...other, status: "archived", version: 2 };
    return other;
  });
  mount();
  await loaded();
  await userEvent.click(await actionButton("В архив", other.title));
  await waitFor(() =>
    expect(
      screen.queryByRole("link", { name: other.title }),
    ).not.toBeInTheDocument(),
  );
  expect(screen.getByTestId("location")).toHaveTextContent(path);
  expect(chatsApi.updateChat).toHaveBeenCalledWith(
    chat.workspace_id,
    other.id,
    { status: "archived", version: 1 },
    expect.any(AbortSignal),
  );
});

it("удаление другого чата требует подтверждения и не закрывает текущий", async () => {
  const other = anotherChat();
  let exists = true;
  vi.mocked(chatsApi.listChats).mockImplementation(async () => ({
    items: exists ? [chat, other] : [chat],
    next_cursor: null,
  }));
  vi.mocked(chatsApi.deleteChat).mockImplementation(async () => {
    exists = false;
  });
  mount();
  await loaded();
  await userEvent.click(await actionButton("Удалить чат", other.title));
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();
  await userEvent.click(
    screen.getByRole("button", { name: "Отмена", exact: true }),
  );
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();
  await userEvent.click(await actionButton("Удалить чат", other.title));
  await userEvent.click(
    screen.getByRole("button", { name: "Удалить", exact: true }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("link", { name: other.title }),
    ).not.toBeInTheDocument(),
  );
  expect(screen.getByTestId("location")).toHaveTextContent(path);
  expect(chatsApi.deleteChat).toHaveBeenCalledExactlyOnceWith(
    chat.workspace_id,
    other.id,
    expect.any(AbortSignal),
  );
});

it("409 другого чата обновляет версии без автоматического повторного PATCH", async () => {
  let other = anotherChat();
  vi.mocked(chatsApi.listChats).mockImplementation(async () => ({
    items: [chat, other],
    next_cursor: null,
  }));
  vi.mocked(chatsApi.updateChat)
    .mockImplementationOnce(async () => {
      other = { ...other, version: 2, title: "Изменён другим клиентом" };
      throw new ApiRequestError(
        409,
        "conflict",
        "Чат изменён в другой вкладке.",
        { code: "version_conflict" },
      );
    })
    .mockImplementationOnce(async (_ws, _id, patch) => {
      other = { ...other, title: patch.title!, version: 3 };
      return other;
    });
  mount();
  await loaded();
  await userEvent.click(await actionButton("Переименовать", other.title));
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );
  await screen.findByRole("link", { name: "Изменён другим клиентом" });
  expect(chatsApi.updateChat).toHaveBeenCalledTimes(1);
  await userEvent.click(await actionButton("Переименовать", other.title));
  await userEvent.click(
    screen.getByRole("button", { name: "Сохранить", exact: true }),
  );
  await waitFor(() => expect(chatsApi.updateChat).toHaveBeenCalledTimes(2));
  expect(vi.mocked(chatsApi.updateChat).mock.calls[1][2].version).toBe(2);
});

it("выход отменяет действие над другим чатом и игнорирует поздний ответ", async () => {
  const other = anotherChat();
  const pending = deferred<Chat>();
  vi.mocked(chatsApi.listChats).mockResolvedValue({
    items: [chat, other],
    next_cursor: null,
  });
  vi.mocked(chatsApi.updateChat).mockReturnValueOnce(pending.promise);
  mount();
  await loaded();
  await userEvent.click(await actionButton("В архив", other.title));
  const signal = vi.mocked(chatsApi.updateChat).mock.calls[0][3];
  act(() => notifySessionExpired());
  await screen.findByRole("heading", { name: "Вход" });
  expect(signal?.aborted).toBe(true);
  await act(async () =>
    pending.resolve({ ...other, title: "Поздние личные данные", version: 2 }),
  );
  expect(screen.queryByText("Поздние личные данные")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: other.title }),
  ).not.toBeInTheDocument();
});

it("Beta удаление своего чата разрешено в архивном пространстве", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...workspaceFixture,
    status: "archived",
  });
  mount();
  await loaded();
  await userEvent.click(await actionButton("Удалить чат"));
  const dialog = await screen.findByRole("dialog", { name: "Удалить чат?" });
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Удалить", exact: true }),
  );
  await waitFor(() => expect(chatsApi.deleteChat).toHaveBeenCalledOnce());
});

it("двойной клик по заголовку при скрытой панели открывает переименование текущего чата", async () => {
  mount();
  await loaded();
  await userEvent.click(
    screen.getByRole("button", { name: "Свернуть панель чатов" }),
  );
  await userEvent.dblClick(screen.getByRole("heading", { name: chat.title }));
  expect(await screen.findByLabelText("Название чата")).toHaveValue(chat.title);
});
