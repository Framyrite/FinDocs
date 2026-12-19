import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { foldersApi } from "./folders";
import { ApiResponseError } from "./errors";

vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const workspace = "test-team";
const parent = {
  id: "parent",
  workspace_id: workspace,
  parent_id: null,
  depth: 1,
  document_count: 0,
  name: "Лекции",
  version: 2,
  created_at: "2026-01-01T10:00:00Z",
  updated_at: "2026-01-01T10:00:00Z",
};
const child = { ...parent, id: "child", parent_id: parent.id, depth: 2 };
const reply = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "Content-Type": "application/json" },
  });
beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=test; path=/";
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "findocs_csrf=; Max-Age=0; path=/";
});
it("принимает дерево независимо от порядка записей", async () => {
  fetchMock.mockResolvedValueOnce(reply({ items: [child, parent] }));
  await expect(foldersApi.list(workspace)).resolves.toEqual({
    items: [child, parent],
  });
});
it.each([
  [parent, parent],
  [child],
  [{ ...parent, workspace_id: "other" }],
  [parent, { ...child, depth: 3 }],
  [{ ...parent, parent_id: parent.id }],
])("не передаёт некорректное дерево в библиотеку %#", async (...items) => {
  fetchMock.mockResolvedValueOnce(reply({ items }));
  await expect(foldersApi.list(workspace)).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});
it("переименование оставляет родителя прежним, явный null перемещает в корень", async () => {
  for (const patch of [
    { version: 2, name: "Курс" },
    { version: 2, parent_id: null },
  ]) {
    fetchMock.mockResolvedValueOnce(reply(child));
    await foldersApi.update(workspace, child.id, patch);
    expect(fetchMock.mock.lastCall?.[1]?.body).toBe(JSON.stringify(patch));
  }
});
it("смена роли во время изменения не вызывает автоматический повтор", async () => {
  fetchMock.mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        error: { code: "forbidden", message: "Недостаточно прав." },
      }),
      { status: 403, headers: { "Content-Type": "application/json" } },
    ),
  );
  await expect(foldersApi.remove(workspace, child.id)).rejects.toMatchObject({
    status: 403,
    code: "forbidden",
  });
  expect(fetchMock).toHaveBeenCalledOnce();
});
