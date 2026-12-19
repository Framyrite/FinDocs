import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import errorFixture from "../../../qa/contracts/fixtures/error_response.json";
import type { Workspace } from "../types/api-v1";
import { ApiCsrfError, ApiNetworkError, ApiResponseError } from "./errors";
import { workspacesApi } from "./workspaces";

vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const workspace: Workspace = {
  ...workspaceFixture,
  kind: "shared",
  status: "active",
  my_role: "owner",
  name: "Совместные материалы",
  member_count: 2,
  version: 7,
};
const newOwner = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const password = "test-password-for-confirmation";
const path = `/api/v1/workspaces/${workspace.id}`;
const operations = [
  {
    name: "создание",
    url: "/api/v1/workspaces",
    method: "POST",
    status: 201,
    body: { name: workspace.name },
    response: workspace,
    call: (signal?: AbortSignal) =>
      workspacesApi.createWorkspace({ name: workspace.name }, signal),
  },
  {
    name: "переименование",
    url: path,
    method: "PATCH",
    status: 200,
    body: { version: 7, name: "Новое имя" },
    response: { ...workspace, name: "Новое имя", version: 8 },
    call: (signal?: AbortSignal) =>
      workspacesApi.updateWorkspace(
        workspace.id,
        { version: 7, name: "Новое имя" },
        signal,
      ),
  },
  {
    name: "удаление",
    url: path,
    method: "DELETE",
    status: 202,
    body: { version: 7, confirm_name: workspace.name },
    response: {
      ...workspace,
      status: "pending_deletion",
      delete_after: "2027-01-01T10:00:00Z",
      version: 8,
    },
    call: (signal?: AbortSignal) =>
      workspacesApi.deleteWorkspace(
        workspace.id,
        { version: 7, confirm_name: workspace.name },
        signal,
      ),
  },
  {
    name: "архивирование",
    url: `${path}/archive`,
    method: "POST",
    status: 200,
    body: { version: 7 },
    response: {
      ...workspace,
      status: "archived",
      archived_at: "2026-12-01T10:00:00Z",
      version: 8,
    },
    call: (signal?: AbortSignal) =>
      workspacesApi.archiveWorkspace(workspace.id, { version: 7 }, signal),
  },
  {
    name: "разархивация",
    url: `${path}/unarchive`,
    method: "POST",
    status: 200,
    body: { version: 7 },
    response: { ...workspace, version: 8 },
    call: (signal?: AbortSignal) =>
      workspacesApi.unarchiveWorkspace(workspace.id, { version: 7 }, signal),
  },
  {
    name: "восстановление",
    url: `${path}/restore`,
    method: "POST",
    status: 200,
    body: { version: 7 },
    response: { ...workspace, version: 8 },
    call: (signal?: AbortSignal) =>
      workspacesApi.restoreWorkspace(workspace.id, { version: 7 }, signal),
  },
  {
    name: "передача владения",
    url: `${path}/transfer-ownership`,
    method: "POST",
    status: 200,
    body: { version: 7, new_owner_id: newOwner, password },
    response: { ...workspace, my_role: "editor", version: 8 },
    call: (signal?: AbortSignal) =>
      workspacesApi.transferOwnership(
        workspace.id,
        { version: 7, new_owner_id: newOwner, password },
        signal,
      ),
  },
];
function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
function error(code: string, status: number) {
  return reply(
    {
      error: {
        ...errorFixture.error,
        code,
        message: "Операция недоступна.",
        details: { current_version: 8 },
      },
    },
    status,
  );
}
beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=first-token; path=/";
});
afterEach(() => {
  document.cookie = "findocs_csrf=; Max-Age=0; path=/";
  vi.unstubAllGlobals();
});

describe.each(operations)("Пространства Beta: $name", (operation) => {
  it("передаёт контрактное тело, cookie, CSRF и сигнал; принимает серверный ресурс", async () => {
    const controller = new AbortController();
    fetchMock.mockResolvedValueOnce(
      reply(operation.response, operation.status),
    );
    await expect(operation.call(controller.signal)).resolves.toEqual(
      operation.response,
    );
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(fetchMock).toHaveBeenCalledWith(
      operation.url,
      expect.objectContaining({
        method: operation.method,
        body: JSON.stringify(operation.body),
        signal: controller.signal,
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      }),
    );
    const headers = new Headers(fetchMock.mock.calls[0][1]?.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-CSRF-Token")).toBe("first-token");
    expect(String(fetchMock.mock.calls[0][0])).not.toContain(password);
    expect(String(fetchMock.mock.calls[0][0])).not.toContain(workspace.name);
  });
  it("не отправляет изменение без CSRF cookie", async () => {
    document.cookie = "findocs_csrf=; Max-Age=0; path=/";
    await expect(operation.call()).rejects.toBeInstanceOf(ApiCsrfError);
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it("отклоняет повреждённый успешный ответ", async () => {
    fetchMock.mockResolvedValueOnce(
      reply({ ...operation.response, usage: null }, operation.status),
    );
    await expect(operation.call()).rejects.toBeInstanceOf(ApiResponseError);
  });
  it("не принимает пустой 204 вместо серверного ресурса", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(operation.call()).rejects.toBeInstanceOf(ApiResponseError);
  });
  it("сохраняет конфликт версии без автоматического изменения и повторов", async () => {
    fetchMock.mockResolvedValueOnce(error("version_conflict", 409));
    await expect(operation.call()).rejects.toMatchObject({
      status: 409,
      code: "version_conflict",
      details: { current_version: 8 },
    });
    expect(fetchMock).toHaveBeenCalledOnce();
  });
  it("сетевая ошибка не включает mock и не повторяет изменение", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(operation.call()).rejects.toBeInstanceOf(ApiNetworkError);
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});
it.each(
  operations.filter((operation) => operation.url !== "/api/v1/workspaces"),
)("$name: не принимает ресурс другого пространства", async (operation) => {
  fetchMock.mockResolvedValueOnce(
    reply({ ...operation.response, id: newOwner }, operation.status),
  );
  await expect(operation.call()).rejects.toBeInstanceOf(ApiResponseError);
});
it("GET не принимает корректный ресурс с чужим ID", async () => {
  fetchMock.mockResolvedValueOnce(reply({ ...workspace, id: newOwner }));
  await expect(workspacesApi.getWorkspace(workspace.id)).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});
it.each([
  [403, "forbidden"],
  [404, "workspace_not_found"],
  [409, "workspace_archived"],
] as const)("сохраняет HTTP %s и код %s", async (status, code) => {
  fetchMock.mockResolvedValueOnce(error(code, status));
  await expect(
    workspacesApi.updateWorkspace(workspace.id, {
      name: "Новое имя",
      version: 7,
    }),
  ).rejects.toMatchObject({ status, code });
  expect(fetchMock).toHaveBeenCalledOnce();
});
it("DELETE сохраняет confirm_name дословно и срок удаления из ответа", async () => {
  const result = {
    ...workspace,
    status: "pending_deletion",
    delete_after: "2027-01-01T10:00:00Z",
    version: 8,
  };
  fetchMock.mockResolvedValueOnce(reply(result, 202));
  const name = " Название с пробелами ";
  await expect(
    workspacesApi.deleteWorkspace(workspace.id, {
      version: 7,
      confirm_name: name,
    }),
  ).resolves.toEqual(result);
  expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
    version: 7,
    confirm_name: name,
  });
});
it("перечитывает CSRF cookie при следующем действии", async () => {
  fetchMock.mockImplementation(async () => reply(workspace));
  await workspacesApi.archiveWorkspace(workspace.id, { version: 7 });
  document.cookie = "findocs_csrf=next-token; path=/";
  await workspacesApi.unarchiveWorkspace(workspace.id, { version: 8 });
  expect(
    new Headers(fetchMock.mock.calls[1][1]?.headers).get("X-CSRF-Token"),
  ).toBe("next-token");
});
it("сохраняет AbortError при отмене запроса вместо сетевой ошибки или повтора", async () => {
  const controller = new AbortController();
  const aborted = new DOMException("Aborted", "AbortError");
  fetchMock.mockImplementationOnce(
    (_url, init) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(aborted), {
          once: true,
        });
      }),
  );
  const result = workspacesApi.restoreWorkspace(
    workspace.id,
    { version: 7 },
    controller.signal,
  );
  controller.abort();
  await expect(result).rejects.toBe(aborted);
  expect(fetchMock).toHaveBeenCalledOnce();
});
