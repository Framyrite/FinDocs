import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { request } from "../api/client";
import { subscribeWorkspaceInvalidation } from "./workspace-events";

vi.mock("../api/config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const id = "55555555-5555-4555-8555-555555555555";
const base = `/v1/workspaces/${id}`;
let unsubscribe: (() => void) | null = null;
beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  unsubscribe?.();
  unsubscribe = null;
  vi.unstubAllGlobals();
});
it.each([
  {
    name: "потеря доступа к пространству",
    endpoint: `${base}/documents`,
    status: 404,
    code: "workspace_not_found",
    event: { workspaceId: id, accessLost: true },
  },
  {
    name: "пространство стало архивным",
    endpoint: `${base}/chats/ask`,
    status: 409,
    code: "workspace_archived",
    event: { workspaceId: id, accessLost: false },
  },
  {
    name: "изменились права",
    endpoint: `${base}/documents`,
    status: 403,
    code: "forbidden",
    event: { workspaceId: id, accessLost: false },
  },
  {
    name: "удалён один документ",
    endpoint: `${base}/documents/one`,
    status: 404,
    code: "document_not_found",
    event: null,
  },
  {
    name: "отсутствует оригинал",
    endpoint: `${base}/documents/one/original`,
    status: 404,
    code: "blob_not_found",
    event: null,
  },
  {
    name: "CSRF",
    endpoint: `${base}/documents`,
    status: 403,
    code: "csrf_failed",
    event: null,
  },
  {
    name: "GET метаданных обрабатывает загрузчик",
    endpoint: base,
    status: 404,
    code: "workspace_not_found",
    event: null,
  },
  {
    name: "некорректный escape в пути",
    endpoint: "/v1/workspaces/%bad/documents",
    status: 404,
    code: "workspace_not_found",
    event: null,
  },
])(
  "$name: сохраняет ошибку и не повторяет запрос",
  async ({ endpoint, status, code, event }) => {
    const listener = vi.fn();
    unsubscribe = subscribeWorkspaceInvalidation(listener);
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code,
            message: "Ошибка операции",
            details: {},
            request_id: "test-request",
          },
        }),
        { status, headers: { "Content-Type": "application/json" } },
      ),
    );
    await expect(request(endpoint)).rejects.toMatchObject({ status, code });
    if (event) expect(listener).toHaveBeenCalledWith(event);
    else expect(listener).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledOnce();
  },
);
