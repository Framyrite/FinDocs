import { afterEach, beforeEach, expect, it, vi } from "vitest";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import pageFixture from "../../../qa/contracts/fixtures/document_page.json";
import type { DocumentListParams } from "../types/api-v1";
import { documentsApi } from "./documents";
import { ApiRequestError, ApiResponseError } from "./errors";

vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();
const workspaceId = documentFixture.workspace_id;
const documentId = documentFixture.id;
const collection = `/api/v1/workspaces/${workspaceId}/documents`;

function reply(body: unknown, status = 200, headers: HeadersInit = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...headers,
    },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=document-test-csrf; Path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
});

it("запрашивает документы пространства и передаёт сигнал отмены", async () => {
  const controller = new AbortController();
  fetchMock.mockResolvedValueOnce(reply(pageFixture));

  await expect(
    documentsApi.listDocuments(workspaceId, {}, controller.signal),
  ).resolves.toEqual(pageFixture);

  expect(fetchMock).toHaveBeenCalledWith(
    `${collection}`,
    expect.objectContaining({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
    }),
  );
});

it("передаёт фильтры, сортировку и cursor без потери спецсимволов", async () => {
  fetchMock.mockResolvedValueOnce(reply(pageFixture));

  const params: DocumentListParams = {
    limit: 25,
    cursor: "opaque+/cursor==",
    q: "договор & аренда",
    status: "ready",
    created_from: "2026-12-01T00:00:00Z",
    created_to: "2026-12-06T23:59:59Z",
    sort: "filename",
    order: "asc",
  };

  await documentsApi.listDocuments(workspaceId, params);

  const url = new URL(String(fetchMock.mock.calls[0][0]), "http://localhost");

  expect(url.pathname).toBe(collection);

  for (const [key, value] of Object.entries(params)) {
    expect(url.searchParams.get(key)).toBe(String(value));
  }

  expect(url.searchParams.get("format")).toBeNull();
});

it("передаёт папку, исключая неизвестные параметры даже из внешнего объекта", async () => {
  fetchMock.mockResolvedValueOnce(reply(pageFixture));

  const params = {
    q: "договор",
    folder_id: "foreign-folder",
    format: "pdf",
    unexpected: "value",
  };

  await documentsApi.listDocuments(workspaceId, params);

  const url = new URL(String(fetchMock.mock.calls[0][0]), "http://localhost");

  expect([...url.searchParams.entries()]).toEqual([
    ["format", "pdf"],
    ["folder_id", "foreign-folder"],
    ["q", "договор"],
  ]);
});

it("сохраняет пустую страницу с total и next_cursor", async () => {
  const empty = {
    items: [],
    total: 0,
    next_cursor: null,
  };

  fetchMock.mockResolvedValueOnce(reply(empty));

  await expect(documentsApi.listDocuments(workspaceId)).resolves.toEqual(empty);
});

it.each([
  { ...pageFixture, items: null },
  { ...pageFixture, total: "1" },
  { ...pageFixture, next_cursor: {} },
  {
    ...pageFixture,
    items: [
      {
        ...documentFixture,
        workspace_id: "other-workspace",
      },
    ],
  },
])(
  "не принимает некорректную страницу или документ другого пространства: %j",
  async (body) => {
    fetchMock.mockResolvedValueOnce(reply(body));

    await expect(
      documentsApi.listDocuments(workspaceId),
    ).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it.each(["uploaded", "processing", "ready", "error"])(
  "получает документ для polling со статусом %s",
  async (status) => {
    const controller = new AbortController();

    const body = {
      ...documentFixture,
      status,
      error_code: status === "error" ? "txt_encoding" : null,
      error_message: status === "error" ? "Не удалось прочитать файл." : null,
    };

    fetchMock.mockResolvedValueOnce(reply(body));

    await expect(
      documentsApi.getDocument(workspaceId, documentId, controller.signal),
    ).resolves.toEqual(body);

    expect(fetchMock).toHaveBeenCalledWith(
      `${collection}/${documentId}`,
      expect.objectContaining({
        signal: controller.signal,
      }),
    );
  },
);

it.each([{ id: "other-document" }, { workspace_id: "other-workspace" }])(
  "отклоняет ответ не для запрошенного документа: %j",
  async (patch) => {
    fetchMock.mockResolvedValueOnce(reply({ ...documentFixture, ...patch }));

    await expect(
      documentsApi.getDocument(workspaceId, documentId),
    ).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it("загружает один файл через multipart с CSRF и возвращает принятый документ", async () => {
  const file = new File(["Текст договора"], "пример.txt", {
    type: "text/plain",
  });
  const controller = new AbortController();

  const accepted = {
    ...documentFixture,
    status: "uploaded",
  };

  fetchMock.mockResolvedValueOnce(reply(accepted, 202));

  await expect(
    documentsApi.uploadDocument(workspaceId, file, controller.signal),
  ).resolves.toEqual(accepted);

  const [url, options] = fetchMock.mock.calls[0];

  expect(url).toBe(collection);
  expect(options).toMatchObject({
    method: "POST",
    signal: controller.signal,
    credentials: "same-origin",
  });

  const body = options?.body as FormData;

  expect([...body.keys()]).toEqual(["file"]);
  expect(body.get("file")).toBe(file);

  const headers = new Headers(options?.headers);

  expect(headers.get("X-CSRF-Token")).toBe("document-test-csrf");
  expect(headers.has("Content-Type")).toBe(false);
});

it("проверяет структуру ответа загрузки и принадлежность пространству", async () => {
  const file = new File(["Текст"], "пример.txt");

  fetchMock.mockResolvedValueOnce(
    reply(
      {
        ...documentFixture,
        workspace_id: "other-workspace",
      },
      202,
    ),
  );

  await expect(
    documentsApi.uploadDocument(workspaceId, file),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it.each([
  [409, "document_limit_reached"],
  [413, "file_too_large"],
  [415, "unsupported_format"],
  [422, "empty_file"],
  [429, "too_many_requests"],
  [507, "insufficient_storage"],
] as const)(
  "сохраняет ошибку загрузки HTTP %s / %s без автоматического повтора",
  async (status, code) => {
    fetchMock.mockResolvedValueOnce(
      reply(
        {
          error: {
            code,
            message: "Не удалось загрузить файл.",
            request_id: "upload-test",
          },
        },
        status,
        status === 429 ? { "Retry-After": "3" } : {},
      ),
    );

    const file = new File(["Текст"], "пример.txt");
    const result = documentsApi.uploadDocument(workspaceId, file);

    await expect(result).rejects.toMatchObject({
      name: "ApiRequestError",
      status,
      code,
      serverMessage: "Не удалось загрузить файл.",
      retryAfterSeconds: status === 429 ? 3 : undefined,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
  },
);

it("передаёт invalid_cursor вызывающему коду для сброса пагинации", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "invalid_cursor",
          message: "Курсор недействителен.",
          request_id: "cursor-test",
        },
      },
      400,
    ),
  );

  await expect(
    documentsApi.listDocuments(workspaceId, {
      cursor: "expired",
    }),
  ).rejects.toMatchObject({
    status: 400,
    code: "invalid_cursor",
  });

  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("обрабатывает удаление с пустым ответом 204 и передаёт CSRF", async () => {
  const controller = new AbortController();

  fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

  await expect(
    documentsApi.deleteDocument(workspaceId, documentId, controller.signal),
  ).resolves.toBeUndefined();

  expect(fetchMock).toHaveBeenCalledWith(
    `${collection}/${documentId}`,
    expect.objectContaining({
      method: "DELETE",
      signal: controller.signal,
    }),
  );

  expect(
    new Headers(fetchMock.mock.calls[0][1]?.headers).get("X-CSRF-Token"),
  ).toBe("document-test-csrf");
});

it("не изображает успешное удаление при 404", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          code: "document_not_found",
          message: "Документ недоступен.",
          request_id: "delete-test",
        },
      },
      404,
    ),
  );

  await expect(
    documentsApi.deleteDocument(workspaceId, documentId),
  ).rejects.toBeInstanceOf(ApiRequestError);

  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("сохраняет отмену запроса без превращения в сетевую ошибку", async () => {
  const controller = new AbortController();
  const error = new DOMException("Запрос отменён", "AbortError");

  controller.abort();
  fetchMock.mockRejectedValueOnce(error);

  await expect(
    documentsApi.getDocument(workspaceId, documentId, controller.signal),
  ).rejects.toBe(error);
});

it("Beta multipart сохраняет выбранную папку, Content-Type выставляет браузер", async () => {
  fetchMock.mockResolvedValueOnce(reply(documentFixture, 202));
  await documentsApi.uploadDocument(
    workspaceId,
    new File(["pdf"], "course.pdf"),
    undefined,
    "folder-id",
  );
  const options = fetchMock.mock.lastCall?.[1];
  expect((options?.body as FormData).get("folder_id")).toBe("folder-id");
  expect(new Headers(options?.headers).get("Content-Type")).toBeNull();
});
it("PATCH документа отправляет version и явный null для корня", async () => {
  fetchMock.mockResolvedValueOnce(reply(documentFixture));
  await documentsApi.updateDocument(workspaceId, documentId, {
    version: 7,
    folder_id: null,
  });
  expect(fetchMock.mock.lastCall?.[1]?.body).toBe(
    JSON.stringify({ version: 7, folder_id: null }),
  );
});
it("reprocess не загружает оригинал повторно и возвращает ready с операцией", async () => {
  const result = {
    ...documentFixture,
    operation: {
      kind: "reprocess",
      state: "queued",
      error_code: null,
      error_message: null,
    },
  };
  fetchMock.mockResolvedValueOnce(reply(result, 202));
  await expect(
    documentsApi.reprocessDocument(workspaceId, documentId),
  ).resolves.toEqual(result);
  expect(fetchMock.mock.lastCall?.[0]).toBe(
    collection + "/" + documentId + "/reprocess",
  );
  expect(fetchMock.mock.lastCall?.[1]).toMatchObject({ method: "POST" });
  expect(fetchMock.mock.lastCall?.[1]?.body).toBeUndefined();
});
