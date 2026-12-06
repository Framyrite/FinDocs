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
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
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

function mount() {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <Routes>
          <Route element={<RequireAuth />}>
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
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function loaded() {
  await screen.findByRole("heading", { name: chat.title });
}

async function menu() {
  await userEvent.click(
    screen.getByRole("button", { name: "Чаты", exact: true }),
  );
  return screen.findByRole("region", { name: "Список чатов" });
}

beforeEach(() => {
  vi.resetAllMocks();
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
  expect(chatsApi.listChats).not.toHaveBeenCalled();
});

it("меню чатов загружает список только после открытия; Escape закрывает его", async () => {
  mount();
  await loaded();
  const panel = await menu();

  expect(
    await within(panel).findByRole("link", { name: chat.title }),
  ).toHaveAttribute("href", path);

  await userEvent.keyboard("{Escape}");

  expect(
    screen.queryByRole("region", { name: "Список чатов" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Чаты", exact: true }),
  ).toHaveFocus();
});

it("поиск и архив передаются серверу; следующая страница использует курсор", async () => {
  vi.mocked(chatsApi.listChats).mockResolvedValue({
    items: [chat],
    next_cursor: "older",
  });

  mount();
  await loaded();
  const panel = await menu();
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
  const panel = await menu();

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

  await userEvent.click(
    screen.getByRole("button", { name: "Переименовать", exact: true }),
  );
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

  await userEvent.click(
    screen.getByRole("button", { name: "Переименовать", exact: true }),
  );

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

  await userEvent.click(screen.getByRole("button", { name: "В архив" }));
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
  await userEvent.click(screen.getByRole("button", { name: "В архив" }));
  await screen.findByText("Чат в архиве. Доступно только чтение.");

  expect(
    screen.getByRole("button", { name: "Переименовать", exact: true }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Удалить чат", exact: true }),
  ).toBeEnabled();

  await userEvent.click(
    screen.getByRole("button", { name: "Вернуть из архива" }),
  );

  await waitFor(() =>
    expect(chatsApi.updateChat).toHaveBeenLastCalledWith(
      chat.workspace_id,
      chat.id,
      { version: 2, status: "active" },
      expect.any(AbortSignal),
    ),
  );
});

it("удаление требует подтверждения и возвращает в библиотеку", async () => {
  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: "Удалить чат", exact: true }),
  );
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();

  await userEvent.click(
    screen.getByRole("button", { name: "Отмена", exact: true }),
  );
  expect(chatsApi.deleteChat).not.toHaveBeenCalled();

  await userEvent.click(
    screen.getByRole("button", { name: "Удалить чат", exact: true }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Удалить", exact: true }),
  );

  await screen.findByRole("heading", { name: "Библиотека" });
  expect(chatsApi.deleteChat).toHaveBeenCalledTimes(1);
});

it("сетевая ошибка PATCH сохраняет диалог и позволяет явный повтор", async () => {
  vi.mocked(chatsApi.updateChat)
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce({ ...chat, title: "После повтора", version: 2 });

  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: "Переименовать", exact: true }),
  );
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
  await userEvent.click(screen.getByRole("button", { name: "В архив" }));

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

it("архивное пространство блокирует изменения чата и создание", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...workspaceFixture,
    status: "archived",
  });

  mount();
  await loaded();

  expect(screen.getByRole("button", { name: "В архив" })).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Удалить чат", exact: true }),
  ).toBeDisabled();

  const panel = await menu();
  expect(
    within(panel).getByRole("button", { name: "Новый чат" }),
  ).toBeDisabled();
});

it("истечение сессии отменяет незавершённое создание и не принимает его результат", async () => {
  const pending = deferred<Chat>();
  vi.mocked(chatsApi.createChat).mockReturnValueOnce(pending.promise);

  mount();
  await loaded();
  const panel = await menu();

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
  const panel = await menu();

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
  mount();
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
  const panel = await menu();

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
  await act(async () =>
    pending.resolve({
      ...exchange,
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
