import { afterEach, beforeEach, expect, it, vi } from "vitest";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "./documents";
import { getDownloadFilename } from "./download";
import { ApiNetworkError, ApiResponseError } from "./errors";
import { onSessionExpired } from "./session-events";

vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();
const workspaceId = documentFixture.workspace_id;
const documentId = documentFixture.id;

function fileResponse(
  headers: HeadersInit = {},
  status = 200,
  body = "Текст договора",
) {
  const resultHeaders = new Headers(headers);

  if (!resultHeaders.has("Content-Type")) {
    resultHeaders.set("Content-Type", "application/octet-stream");
  }

  if (!resultHeaders.has("Content-Disposition")) {
    resultHeaders.set(
      "Content-Disposition",
      'attachment; filename="document.txt"',
    );
  }

  return new Response(body, {
    status,
    headers: resultHeaders,
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => vi.unstubAllGlobals());

it.each([
  ['attachment; filename="report.txt"', "report.txt"],
  ['attachment; filename="report;2026.txt"', "report;2026.txt"],
  [
    "attachment; filename=fallback.txt; filename*=UTF-8''%D0%9E%D1%82%D1%87%D1%91%D1%82.txt",
    "Отчёт.txt",
  ],
  ["attachment; filename*=UTF-8'ru'%D0%A2%D0%B5%D1%81%D1%82.txt", "Тест.txt"],
  [
    "attachment; filename=fallback.txt; filename*=UTF-8''%E0%A4%A",
    "fallback.txt",
  ],
  [
    "attachment; filename=fallback.txt; filename*=ISO-8859-1''report.txt",
    "fallback.txt",
  ],
  ["attachment; filename=../../report.txt", "report.txt"],
  ["attachment; filename=CON.txt", "_CON.txt"],
  ["attachment; filename=report?.txt", "report_.txt"],
  [null, null],
  ['inline; filename="report.txt"', null],
  ["attachment", null],
  ['attachment; filename=""', null],
  ['attachment; filename=".."', null],
  ['attachment; filename="first.txt"; filename="second.txt"', null],
])("разбирает имя из Content-Disposition: %s", (header, expected) => {
  expect(getDownloadFilename(header)).toBe(expected);
});

it("получает полный оригинал с UTF-8 именем через общий клиент", async () => {
  const controller = new AbortController();

  fetchMock.mockResolvedValueOnce(
    fileResponse({
      "Content-Disposition":
        "attachment; filename=fallback.txt; filename*=UTF-8''%D0%9E%D1%82%D1%87%D1%91%D1%82.txt",
    }),
  );

  const file = await documentsApi.getOriginal(
    workspaceId,
    documentId,
    controller.signal,
  );

  expect(file.filename).toBe("Отчёт.txt");
  expect(await file.blob.text()).toBe("Текст договора");

  expect(fetchMock).toHaveBeenCalledWith(
    `/api/v1/workspaces/${workspaceId}/documents/${documentId}/original`,
    expect.objectContaining({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    }),
  );

  const headers = new Headers(fetchMock.mock.calls[0][1]?.headers);

  expect(headers.get("Accept")).toBe("application/octet-stream");
  expect(headers.has("Range")).toBe(false);
});

it.each([
  [{ "Content-Type": "text/html" }, 200],
  [{ "Content-Type": "application/json" }, 200],
  [{ "Content-Disposition": "inline; filename=report.txt" }, 200],
  [{ "Content-Disposition": "attachment" }, 200],
  [{}, 206],
] as const)(
  "не принимает некорректный или частичный ответ: %j / %s",
  async (headers, status) => {
    fetchMock.mockResolvedValueOnce(fileResponse(headers, status));

    await expect(
      documentsApi.getOriginal(workspaceId, documentId),
    ).rejects.toBeInstanceOf(ApiResponseError);
  },
);

it("не сохраняет пустой успешный ответ как оригинал", async () => {
  fetchMock.mockResolvedValueOnce(fileResponse({}, 200, ""));

  await expect(
    documentsApi.getOriginal(workspaceId, documentId),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it("передаёт 404 и серверное сообщение без повторного запроса", async () => {
  fetchMock.mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        error: {
          code: "document_not_found",
          message: "Документ недоступен.",
          request_id: "download-test",
        },
      }),
      {
        status: 404,
        headers: { "Content-Type": "application/json" },
      },
    ),
  );

  await expect(
    documentsApi.getOriginal(workspaceId, documentId),
  ).rejects.toMatchObject({
    status: 404,
    code: "document_not_found",
    serverMessage: "Документ недоступен.",
  });

  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it.each(["unauthenticated", "session_expired", "invalid_credentials"])(
  "сохраняет обработку причины HTTP 401 при скачивании: %s",
  async (code) => {
    const expired = vi.fn();
    const unsubscribe = onSessionExpired(expired);

    try {
      fetchMock.mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code,
              message: "Войдите снова.",
              request_id: "download-auth-test",
            },
          }),
          {
            status: 401,
            headers: { "Content-Type": "application/json" },
          },
        ),
      );

      await expect(
        documentsApi.getOriginal(workspaceId, documentId),
      ).rejects.toMatchObject({
        status: 401,
        code,
      });

      expect(expired).toHaveBeenCalledTimes(
        code === "invalid_credentials" ? 0 : 1,
      );
    } finally {
      unsubscribe();
    }
  },
);

it("отмена при чтении тела не возвращает файл предыдущего пользователя", async () => {
  const controller = new AbortController();
  const response = fileResponse();
  let finish!: (value: Blob) => void;

  const read = vi.spyOn(response, "blob").mockReturnValueOnce(
    new Promise<Blob>((resolve) => {
      finish = resolve;
    }),
  );

  fetchMock.mockResolvedValueOnce(response);

  const result = documentsApi.getOriginal(
    workspaceId,
    documentId,
    controller.signal,
  );

  const cancelled = expect(result).rejects.toMatchObject({
    name: "AbortError",
  });

  await vi.waitFor(() => expect(read).toHaveBeenCalled());

  controller.abort();
  finish(new Blob(["Старые данные"]));

  await cancelled;
});

it("показывает сетевую ошибку при обрыве чтения файла", async () => {
  const response = fileResponse();

  vi.spyOn(response, "blob").mockRejectedValueOnce(
    new TypeError("connection lost"),
  );

  fetchMock.mockResolvedValueOnce(response);

  await expect(
    documentsApi.getOriginal(workspaceId, documentId),
  ).rejects.toBeInstanceOf(ApiNetworkError);
});
