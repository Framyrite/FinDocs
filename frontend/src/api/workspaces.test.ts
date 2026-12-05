import { afterEach, beforeEach, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import errorFixture from "../../../qa/contracts/fixtures/error_response.json";
import { ApiRequestError, ApiResponseError } from "./errors";
import { workspacesApi } from "./workspaces";

// Проверяем настоящий клиент на контрактных данных Q1.
vi.mock("./config", () => ({
  API_BASE_URL: "/api",
  USE_MOCK: false,
}));

const fetchMock = vi.fn<typeof fetch>();

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => vi.unstubAllGlobals());

it("получает список пространств с квотами и передаёт сигнал отмены", async () => {
  const controller = new AbortController();
  const body = { items: [workspaceFixture] };

  fetchMock.mockResolvedValueOnce(reply(body));

  await expect(
    workspacesApi.listWorkspaces(controller.signal),
  ).resolves.toEqual(body);

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/workspaces",
    expect.objectContaining({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
    }),
  );
});

it("получает пространство по его ID", async () => {
  const controller = new AbortController();

  fetchMock.mockResolvedValueOnce(reply(workspaceFixture));

  await expect(
    workspacesApi.getWorkspace(workspaceFixture.id, controller.signal),
  ).resolves.toEqual(workspaceFixture);

  expect(fetchMock).toHaveBeenCalledWith(
    `/api/v1/workspaces/${workspaceFixture.id}`,
    expect.objectContaining({ signal: controller.signal }),
  );
});

it("принимает пустой список без подстановки демонстрационного пространства", async () => {
  fetchMock.mockResolvedValueOnce(reply({ items: [] }));

  await expect(workspacesApi.listWorkspaces()).resolves.toEqual({
    items: [],
  });
});

it.each([
  {
    name: "items: null",
    body: { items: null },
  },
  {
    name: "роль передана массивом",
    body: {
      items: [{ ...workspaceFixture, my_role: ["owner"] }],
    },
  },
  {
    name: "состояние передано массивом",
    body: {
      items: [{ ...workspaceFixture, status: ["active"] }],
    },
  },
  {
    name: "usage: null",
    body: {
      items: [{ ...workspaceFixture, usage: null }],
    },
  },
  {
    name: "неизвестная роль",
    body: {
      items: [{ ...workspaceFixture, my_role: "admin" }],
    },
  },
  {
    name: "неверный тип квоты",
    body: {
      items: [
        {
          ...workspaceFixture,
          usage: {
            ...workspaceFixture.usage,
            document_count: "1",
          },
        },
      ],
    },
  },
])("отклоняет $name контролируемой ошибкой", async ({ body }) => {
  fetchMock.mockResolvedValueOnce(reply(body));

  await expect(workspacesApi.listWorkspaces()).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});

it("проверяет ответ отдельного пространства так же, как элементы списка", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({ ...workspaceFixture, status: "unknown" }),
  );

  await expect(
    workspacesApi.getWorkspace(workspaceFixture.id),
  ).rejects.toBeInstanceOf(ApiResponseError);
});

it("сохраняет 404 недоступного пространства без автоматического повтора", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        error: {
          ...errorFixture.error,
          code: "workspace_not_found",
          message: "Пространство не найдено.",
        },
      },
      404,
    ),
  );

  const result = workspacesApi.getWorkspace(workspaceFixture.id);

  await expect(result).rejects.toBeInstanceOf(ApiRequestError);
  await expect(result).rejects.toMatchObject({
    status: 404,
    code: "workspace_not_found",
  });

  expect(fetchMock).toHaveBeenCalledOnce();
});
