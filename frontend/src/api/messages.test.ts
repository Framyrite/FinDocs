import { afterEach, beforeEach, expect, it, vi } from "vitest";
import chat from "../../../qa/contracts/fixtures/chat.json";
import exchange from "../../../qa/contracts/fixtures/message_exchange.json";
import page from "../../../qa/contracts/fixtures/message_page.json";
import source from "../../../qa/contracts/fixtures/source_detail.json";
import type { MessageCreate, MessageListParams } from "../types/api-v1";
import { messagesApi } from "./messages";
import { ApiResponseError } from "./errors";

vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();
const path = `/api/v1/workspaces/${chat.workspace_id}/chats/${chat.id}/messages`;
const messageId = exchange.assistant_message.id;
const sourcePath = `${path}/${messageId}/sources/${source.id}`;

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=message-test-csrf; Path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
});

it("читает историю конкретного чата с отменой и без браузерного кэша", async () => {
  const controller = new AbortController();

  fetchMock.mockResolvedValueOnce(reply(page));

  await expect(
    messagesApi.listMessages(chat.workspace_id, chat.id, {}, controller.signal),
  ).resolves.toEqual(page);

  expect(fetchMock).toHaveBeenCalledWith(
    path,
    expect.objectContaining({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
    }),
  );
});

it("передаёт только limit/cursor и сохраняет порядок seq, возвращённый сервером", async () => {
  fetchMock.mockResolvedValueOnce(reply(page));

  const result = await messagesApi.listMessages(chat.workspace_id, chat.id, {
    limit: 2,
    cursor: "opaque+/==",
    order: "desc",
  } as MessageListParams);

  const url = new URL(String(fetchMock.mock.calls[0][0]), "https://localhost");

  expect(Object.fromEntries(url.searchParams)).toEqual({
    limit: "2",
    cursor: "opaque+/==",
  });

  expect(result.items.map((item) => item.seq)).toEqual(
    page.items.map((item) => item.seq),
  );
});

it("не подставляет цитаты и текст в скрытый ответ", async () => {
  const hidden = {
    ...exchange.assistant_message,
    redacted: true,
    content: "",
    sources: [],
  };

  fetchMock.mockResolvedValueOnce(
    reply({
      items: [exchange.user_message, hidden],
      next_cursor: null,
    }),
  );

  const result = await messagesApi.listMessages(chat.workspace_id, chat.id);

  expect(result.items[1]).toEqual(hidden);
});

it.each([
  { items: null, next_cursor: null },
  {
    items: [{ ...exchange.assistant_message, redacted: true }],
    next_cursor: null,
  },
  {
    items: [{ ...exchange.assistant_message, sources: null }],
    next_cursor: null,
  },
])(
  "ошибка структуры истории становится контролируемой ошибкой API",
  async (body) => {
    fetchMock.mockResolvedValueOnce(reply(body));

    await expect(
      messagesApi.listMessages(chat.workspace_id, chat.id),
    ).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it("сохраняет invalid_cursor для контроллера пагинации", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "invalid_cursor",
          message: "Курсор недействителен.",
          details: {},
          request_id: "test-request",
        },
      },
      400,
    ),
  );

  await expect(
    messagesApi.listMessages(chat.workspace_id, chat.id, { cursor: "old" }),
  ).rejects.toMatchObject({
    status: 400,
    code: "invalid_cursor",
  });

  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("каждое открытие источника делает новый GET по полному приватному пути", async () => {
  const controller = new AbortController();

  fetchMock.mockImplementation(async () => reply(source));

  await messagesApi.getSource(
    chat.workspace_id,
    chat.id,
    messageId,
    source.id,
    controller.signal,
  );

  await messagesApi.getSource(
    chat.workspace_id,
    chat.id,
    messageId,
    source.id,
    controller.signal,
  );

  expect(fetchMock).toHaveBeenCalledTimes(2);

  expect(fetchMock).toHaveBeenLastCalledWith(
    sourcePath,
    expect.objectContaining({
      signal: controller.signal,
      cache: "no-store",
    }),
  );
});

it("возвращает серверную цитату с emoji без пересчёта по UTF-16", async () => {
  const value = {
    ...source,
    quote: "😀 точная цитата",
    location_label: "символы 120–245",
    context: null,
  };

  fetchMock.mockResolvedValueOnce(reply(value));

  await expect(
    messagesApi.getSource(chat.workspace_id, chat.id, messageId, source.id),
  ).resolves.toEqual(value);
});

it("410 не заменяется ранее полученной карточкой источника", async () => {
  fetchMock.mockResolvedValueOnce(reply(source)).mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "source_unavailable",
          message: "Источник недоступен.",
          details: {},
          request_id: "test-request",
        },
      },
      410,
    ),
  );

  await messagesApi.getSource(chat.workspace_id, chat.id, messageId, source.id);

  await expect(
    messagesApi.getSource(chat.workspace_id, chat.id, messageId, source.id),
  ).rejects.toMatchObject({
    status: 410,
    code: "source_unavailable",
  });
});

it.each([
  { ...source, id: "another-source" },
  { ...source, context: { before: null, after: "" } },
])("отклоняет другой источник и повреждённый контекст", async (value) => {
  fetchMock.mockResolvedValueOnce(reply(value));

  await expect(
    messagesApi.getSource(chat.workspace_id, chat.id, messageId, source.id),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it("кодирует все идентификаторы приватного пути", async () => {
  fetchMock.mockResolvedValueOnce(reply({ ...source, id: "source#1" }));

  await messagesApi.getSource("ws/1", "chat?1", "message/1", "source#1");

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/workspaces/ws%2F1/chats/chat%3F1/messages/message%2F1/sources/source%231",
    expect.any(Object),
  );
});

const draft: MessageCreate = {
  client_message_id: exchange.user_message.client_message_id,
  question: exchange.user_message.content,
  scope: exchange.user_message.scope as MessageCreate["scope"],
  use_history: exchange.user_message.use_history,
};

it.each([200, 201])(
  "POST %s возвращает связанную пару с JSON-заголовком, CSRF и cookie",
  async (status) => {
    fetchMock.mockResolvedValueOnce(reply(exchange, status));

    const controller = new AbortController();

    await expect(
      messagesApi.createMessage(
        chat.workspace_id,
        chat.id,
        draft,
        controller.signal,
      ),
    ).resolves.toEqual(exchange);

    expect(fetchMock.mock.calls[0][0]).toBe(path);

    const options = fetchMock.mock.calls[0][1]!;

    expect(options).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      signal: controller.signal,
    });
    expect(new Headers(options.headers).get("Content-Type")).toBe(
      "application/json",
    );
    expect(new Headers(options.headers).get("X-CSRF-Token")).toBe(
      "message-test-csrf",
    );
    expect(JSON.parse(options.body as string)).toEqual(draft);
  },
);

it.each(
  [
    { ...exchange, user_message: null },
    { ...exchange, assistant_message: null },
    { ...exchange, chat: { ...exchange.chat, id: "other" } },
    { ...exchange, chat: { ...exchange.chat, workspace_id: "other" } },
    {
      ...exchange,
      assistant_message: {
        ...exchange.assistant_message,
        reply_to_id: "other",
      },
    },
    {
      ...exchange,
      assistant_message: { ...exchange.assistant_message, seq: 100 },
    },
    {
      ...exchange,
      user_message: {
        ...exchange.user_message,
        content: "Другой вопрос",
      },
    },
    {
      ...exchange,
      user_message: {
        ...exchange.user_message,
        use_history: !draft.use_history,
      },
    },
    {
      ...exchange,
      user_message: {
        ...exchange.user_message,
        scope: { type: "documents", document_ids: ["other"] },
      },
    },
    {
      ...exchange,
      assistant_message: {
        ...exchange.assistant_message,
        sources: null,
      },
    },
  ].map((body) => ({ body })),
)("отклоняет чужую или некорректную пару POST", async ({ body }) => {
  fetchMock.mockResolvedValueOnce(reply(body));

  await expect(
    messagesApi.createMessage(chat.workspace_id, chat.id, draft),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it("успешный ответ может быть скрыт: клиент не восстанавливает прежний текст", async () => {
  const hidden = {
    ...exchange,
    assistant_message: {
      ...exchange.assistant_message,
      redacted: true,
      content: "",
      sources: [],
    },
  };

  fetchMock.mockResolvedValueOnce(reply(hidden));

  await expect(
    messagesApi.createMessage(chat.workspace_id, chat.id, draft),
  ).resolves.toEqual(hidden);
});

it("POST с workspace передаёт явный scope, trim и use_history=false", async () => {
  const response = {
    ...exchange,
    user_message: {
      ...exchange.user_message,
      scope: { type: "workspace" },
      use_history: false,
    },
  };

  fetchMock.mockResolvedValueOnce(reply(response, 201));

  await messagesApi.createMessage(chat.workspace_id, chat.id, {
    ...draft,
    question: `  ${draft.question}  `,
    scope: { type: "workspace" },
    use_history: false,
  });

  expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string)).toEqual({
    ...draft,
    scope: { type: "workspace" },
    use_history: false,
  });
});

it("POST не принимает одинаковый ID вопроса и ответа", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({
      ...exchange,
      assistant_message: {
        ...exchange.assistant_message,
        id: exchange.user_message.id,
      },
    }),
  );

  await expect(
    messagesApi.createMessage(chat.workspace_id, chat.id, draft),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it.each([undefined, null, ""])(
  "отклоняет UserMessage без исходного client_message_id (%s)",
  async (key) => {
    fetchMock.mockResolvedValue(
      reply({
        items: [{ ...exchange.user_message, client_message_id: key }],
        next_cursor: null,
      }),
    );
    await expect(
      messagesApi.listMessages(chat.workspace_id, chat.id),
    ).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it("отклоняет POST-ответ с чужим ключом идемпотентности", async () => {
  fetchMock.mockResolvedValue(
    reply({
      ...exchange,
      user_message: {
        ...exchange.user_message,
        client_message_id: "different-key",
      },
    }),
  );
  await expect(
    messagesApi.createMessage(chat.workspace_id, chat.id, draft),
  ).rejects.toBeInstanceOf(ApiResponseError);
});
