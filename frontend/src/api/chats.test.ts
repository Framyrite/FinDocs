import { afterEach, beforeEach, expect, it, vi } from "vitest";
import chatFixture from "../../../qa/contracts/fixtures/chat.json";
import pageFixture from "../../../qa/contracts/fixtures/chat_page.json";
import type { ChatListParams } from "../types/api-v1";
import { chatsApi } from "./chats";
import { ApiRequestError, ApiResponseError } from "./errors";

vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();
const workspaceId = chatFixture.workspace_id;
const chatId = chatFixture.id;
const collection = `/api/v1/workspaces/${workspaceId}/chats`;
const itemPath = `${collection}/${chatId}`;

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=chat-test-csrf; Path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
});

it("получает чаты пространства с cookie и сигналом отмены", async () => {
  const controller = new AbortController();

  fetchMock.mockResolvedValueOnce(reply(pageFixture));

  await expect(
    chatsApi.listChats(workspaceId, {}, controller.signal),
  ).resolves.toEqual(pageFixture);

  expect(fetchMock).toHaveBeenCalledWith(
    collection,
    expect.objectContaining({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
    }),
  );
});

it("передаёт фильтры и курсор без искажения, не добавляя параметры будущих этапов", async () => {
  fetchMock.mockResolvedValueOnce(reply(pageFixture));

  await chatsApi.listChats(workspaceId, {
    limit: 25,
    cursor: "opaque+/cursor==",
    status: "archived",
    q: "аренда & срок",
    sort: "title",
  } as ChatListParams);

  const url = new URL(String(fetchMock.mock.calls[0][0]), "https://localhost");

  expect(Object.fromEntries(url.searchParams)).toEqual({
    limit: "25",
    cursor: "opaque+/cursor==",
    status: "archived",
    q: "аренда & срок",
  });
});

it("получает отдельный чат", async () => {
  fetchMock.mockResolvedValueOnce(reply(chatFixture));

  await expect(chatsApi.getChat(workspaceId, chatId)).resolves.toEqual(
    chatFixture,
  );

  expect(fetchMock).toHaveBeenCalledWith(itemPath, expect.any(Object));
});

it("кодирует ID как отдельные сегменты пути", async () => {
  fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

  await chatsApi.deleteChat("space/other", "chat?extra=1");

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/workspaces/space%2Fother/chats/chat%3Fextra%3D1",
    expect.any(Object),
  );
});

it("создаёт чат без локального автозаголовка", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({ ...chatFixture, title: "Новый чат", title_source: "default" }, 201),
  );

  const result = await chatsApi.createChat(workspaceId);
  const options = fetchMock.mock.calls[0][1]!;

  expect(fetchMock.mock.calls[0][0]).toBe(collection);
  expect(options.method).toBe("POST");
  expect(JSON.parse(options.body as string)).toEqual({});
  expect(new Headers(options.headers).get("X-CSRF-Token")).toBe(
    "chat-test-csrf",
  );
  expect(result.title_source).toBe("default");
});

it("создаёт чат с указанным названием", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({ ...chatFixture, title: "Мой чат", title_source: "user" }, 201),
  );

  await chatsApi.createChat(workspaceId, { title: "Мой чат" });

  expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string)).toEqual({
    title: "Мой чат",
  });
});

it("переименовывает чат с известной версией и принимает серверный title_source", async () => {
  const renamed = {
    ...chatFixture,
    title: "Ручной заголовок",
    title_source: "user",
    version: 2,
  };

  fetchMock.mockResolvedValueOnce(reply(renamed));

  await expect(
    chatsApi.updateChat(workspaceId, chatId, {
      title: "Ручной заголовок",
      version: 1,
    }),
  ).resolves.toEqual(renamed);

  const options = fetchMock.mock.calls[0][1]!;

  expect(options.method).toBe("PATCH");
  expect(JSON.parse(options.body as string)).toEqual({
    title: "Ручной заголовок",
    version: 1,
  });
  expect(new Headers(options.headers).get("X-CSRF-Token")).toBe(
    "chat-test-csrf",
  );
});

it.each(["active", "archived"] as const)(
  "меняет статус на %s с версией, не отправляя заголовок",
  async (status) => {
    fetchMock.mockResolvedValueOnce(
      reply({ ...chatFixture, status, version: 2 }),
    );

    await chatsApi.updateChat(workspaceId, chatId, { status, version: 1 });

    expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string)).toEqual({
      status,
      version: 1,
    });
  },
);

it("сохраняет конфликт версии и не повторяет PATCH автоматически", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "version_conflict",
          message: "Версия изменилась.",
          details: { current_version: 3 },
          request_id: "test-request",
        },
      },
      409,
    ),
  );

  await expect(
    chatsApi.updateChat(workspaceId, chatId, {
      title: "Название",
      version: 1,
    }),
  ).rejects.toMatchObject({
    status: 409,
    code: "version_conflict",
    details: { current_version: 3 },
  });

  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("удаляет чат отдельным DELETE и принимает 204", async () => {
  fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

  await expect(
    chatsApi.deleteChat(workspaceId, chatId),
  ).resolves.toBeUndefined();

  const options = fetchMock.mock.calls[0][1]!;

  expect(fetchMock.mock.calls[0][0]).toBe(itemPath);
  expect(options.method).toBe("DELETE");
  expect(new Headers(options.headers).get("X-CSRF-Token")).toBe(
    "chat-test-csrf",
  );
});

it("404 удаления остаётся ошибкой операции", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "chat_not_found",
          message: "Чат недоступен.",
          details: {},
          request_id: "test-request",
        },
      },
      404,
    ),
  );

  await expect(chatsApi.deleteChat(workspaceId, chatId)).rejects.toBeInstanceOf(
    ApiRequestError,
  );
});

it.each(["get", "create", "update"] as const)(
  "%s отклоняет ответ другого пространства",
  async (method) => {
    fetchMock.mockResolvedValueOnce(
      reply({ ...chatFixture, workspace_id: "another-space" }),
    );

    const operation =
      method === "get"
        ? chatsApi.getChat(workspaceId, chatId)
        : method === "create"
          ? chatsApi.createChat(workspaceId)
          : chatsApi.updateChat(workspaceId, chatId, {
              title: "Название",
              version: 1,
            });

    await expect(operation).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it("отклоняет страницу с чужим чатом и некорректным items", async () => {
  for (const body of [
    { items: [{ ...chatFixture, workspace_id: "another" }], next_cursor: null },
    { items: null, next_cursor: null },
  ]) {
    fetchMock.mockResolvedValueOnce(reply(body));

    await expect(chatsApi.listChats(workspaceId)).rejects.toBeInstanceOf(
      ApiResponseError,
    );
  }
});

it.each(["get", "update"] as const)(
  "%s отклоняет другой chat_id в успешном ответе",
  async (method) => {
    fetchMock.mockResolvedValueOnce(
      reply({ ...chatFixture, id: "another-chat" }),
    );

    const operation =
      method === "get"
        ? chatsApi.getChat(workspaceId, chatId)
        : chatsApi.updateChat(workspaceId, chatId, {
            title: "Название",
            version: 1,
          });

    await expect(operation).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it.each(["default", "title", "rename", "archive"] as const)(
  "%s отправляет JSON с Content-Type и CSRF",
  async (operation) => {
    fetchMock.mockResolvedValueOnce(
      reply(
        chatFixture,
        operation === "default" || operation === "title" ? 201 : 200,
      ),
    );

    if (operation === "default") {
      await chatsApi.createChat(workspaceId);
    } else if (operation === "title") {
      await chatsApi.createChat(workspaceId, { title: "Новый чат" });
    } else {
      await chatsApi.updateChat(
        workspaceId,
        chatId,
        operation === "rename"
          ? { version: 1, title: "Мой чат" }
          : { version: 1, status: "archived" },
      );
    }

    const options = fetchMock.mock.calls[0][1]!;
    const headers = new Headers(options.headers);

    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-CSRF-Token")).toBe("chat-test-csrf");
    expect(options.method).toBe(
      operation === "default" || operation === "title" ? "POST" : "PATCH",
    );
    expect(() => JSON.parse(options.body as string)).not.toThrow();
  },
);
