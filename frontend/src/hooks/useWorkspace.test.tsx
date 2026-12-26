import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import { workspacesApi } from "../api/workspaces";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import type { Workspace, WorkspaceListResponse } from "../types/api-v1";
import { useWorkspace } from "./useWorkspace";

vi.mock("../api/workspaces", () => ({
  workspacesApi: { listWorkspaces: vi.fn(), getWorkspace: vi.fn() },
}));
const personal: Workspace = workspaceFixture;
const shared: Workspace = {
  ...personal,
  id: "55555555-5555-4555-8555-555555555555",
  kind: "shared",
  name: "Команда",
  member_count: 3,
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function mount(id: string | null = shared.id) {
  const session = new AbortController();
  return {
    ...renderHook(({ id, signal }) => useWorkspace(id, signal), {
      initialProps: { id, signal: session.signal },
    }),
    session,
  };
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [personal, shared],
  });
  vi.mocked(workspacesApi.getWorkspace).mockImplementation(async (id) =>
    id === shared.id ? shared : personal,
  );
});
afterEach(cleanup);

it.each(["owner", "editor", "viewer"] as const)(
  "общее пространство: роль %s получает серверные права и квоты",
  async (role) => {
    vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
      ...shared,
      my_role: role,
    });
    const { result } = mount();
    await waitFor(() => expect(result.current.canRead).toBe(true));
    expect(result.current.workspace?.my_role).toBe(role);
    expect(result.current.canEdit).toBe(role !== "viewer");
    expect(result.current.canUpload).toBe(role !== "viewer");
    expect(result.current.remainingStorageBytes).toBe(
      shared.usage.storage_limit_bytes - shared.usage.storage_bytes,
    );
    expect(result.current.workspaces).toEqual([
      personal,
      { ...shared, my_role: role },
    ]);
  },
);
it("не создаёт личное пространство и не запрашивает его вместо доступного общего", async () => {
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [shared],
  });
  const { result } = mount();
  await waitFor(() => expect(result.current.workspace).toEqual(shared));
  expect(workspacesApi.getWorkspace).toHaveBeenCalledOnce();
  expect(workspacesApi.getWorkspace).toHaveBeenCalledWith(
    shared.id,
    expect.any(AbortSignal),
  );
});
it("пустой серверный список не подменяется демо-данными", async () => {
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({ items: [] });
  const { result } = mount();
  await waitFor(() => expect(result.current.isLoading).toBe(false));
  expect(result.current.workspace).toBeNull();
  expect(result.current.fallbackId).toBeNull();
  expect(result.current.error).toBeTruthy();
  expect(workspacesApi.getWorkspace).not.toHaveBeenCalled();
});
it("отсутствующий ID направляется только в подтверждённое сервером доступное пространство", async () => {
  const { result } = mount("99999999-9999-4999-8999-999999999999");
  await waitFor(() => expect(result.current.fallbackId).toBe(personal.id));
  expect(result.current.canRead).toBe(false);
  expect(workspacesApi.getWorkspace).not.toHaveBeenCalled();
});
it.each(["archived", "pending_deletion"] as const)(
  "состояние %s не разрешает изменение содержимого",
  async (status) => {
    vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
      ...shared,
      status,
      delete_after:
        status === "pending_deletion" ? "2027-01-01T10:00:00Z" : null,
    });
    const { result } = mount();
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.canEdit).toBe(false);
    expect(result.current.canUpload).toBe(false);
    expect(result.current.canRead).toBe(status === "archived");
  },
);
it("pending_deletion в некорректном ответе для viewer не открывает данные", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...shared,
    status: "pending_deletion",
    my_role: "viewer",
  });
  const { result } = mount();
  await waitFor(() => expect(result.current.isLoading).toBe(false));
  expect(result.current.workspace).toBeNull();
  expect(result.current.error).toContain("некорректный ответ");
});
it("переключение пространства отменяет старый GET и не принимает его поздний ответ", async () => {
  const pending = deferred<Workspace>();
  vi.mocked(workspacesApi.getWorkspace).mockReturnValueOnce(pending.promise);
  const { result, rerender, session } = mount();
  await waitFor(() =>
    expect(workspacesApi.getWorkspace).toHaveBeenCalledOnce(),
  );
  const signal = vi.mocked(workspacesApi.getWorkspace).mock.calls[0][1];
  rerender({ id: personal.id, signal: session.signal });
  expect(result.current.workspace).toBeNull();
  expect(signal?.aborted).toBe(true);
  await waitFor(() => expect(result.current.workspace).toEqual(personal));
  await act(async () => pending.resolve(shared));
  expect(result.current.workspace).toEqual(personal);
});
it("потеря доступа отменяет приватные запросы до ожидания нового списка", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const contentSignal = result.current.contentSignal;
  const pending = deferred<WorkspaceListResponse>();
  vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
    new ApiRequestError(404, "workspace_not_found"),
  );
  vi.mocked(workspacesApi.listWorkspaces).mockReturnValueOnce(pending.promise);
  let refresh!: Promise<void>;
  act(() => {
    refresh = result.current.refresh();
  });
  await waitFor(() => expect(result.current.workspace).toBeNull());
  expect(contentSignal?.aborted).toBe(true);
  expect(result.current.fallbackId).toBeNull();
  await act(async () => {
    pending.resolve({ items: [personal] });
    await refresh;
  });
  expect(result.current.fallbackId).toBe(personal.id);
});
it("смена роли отменяет старые запросы и оставляет новое разрешённое чтение", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const contentSignal = result.current.contentSignal;
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce({
    ...shared,
    my_role: "viewer",
    version: 2,
  });
  await act(async () => result.current.refresh());
  expect(contentSignal?.aborted).toBe(true);
  expect(result.current.contentSignal?.aborted).toBe(false);
  expect(result.current.contentVersion).toBe(1);
  expect(result.current.canEdit).toBe(false);
  expect(result.current.canRead).toBe(true);
});
it("обновление одних квот не сбрасывает чат или форму", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const contentSignal = result.current.contentSignal;
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce({
    ...shared,
    usage: { ...shared.usage, document_count: 10 },
  });
  await act(async () => result.current.refresh());
  expect(result.current.contentSignal).toBe(contentSignal);
  expect(contentSignal?.aborted).toBe(false);
  expect(result.current.contentVersion).toBe(0);
  expect(result.current.workspace?.usage.document_count).toBe(10);
});
it("временный сбой проверки не превращается в потерю доступа или пустое пространство", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  await act(async () => result.current.refresh());
  expect(result.current.workspace).toEqual(shared);
  expect(result.current.refreshError).toBeTruthy();
  expect(result.current.fallbackId).toBeNull();
  await act(async () => result.current.refresh());
  expect(result.current.refreshError).toBeNull();
});
it("фокус запускает проверку пространства, постоянного polling нет", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  act(() => window.dispatchEvent(new Event("focus")));
  await waitFor(() =>
    expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(2),
  );
});
it("выход отменяет и запросы метаданных, и приватные операции", async () => {
  const { result, session } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const signal = result.current.contentSignal;
  act(() => session.abort());
  expect(signal?.aborted).toBe(true);
  expect(result.current.workspace).toBeNull();
  expect(result.current.workspaces).toEqual([]);
});

it("недоступность другого пространства не сбрасывает текущий экран", async () => {
  const { notifyWorkspaceInvalidated } =
    await import("../workspaces/workspace-events");
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const signal = result.current.contentSignal;
  act(() =>
    notifyWorkspaceInvalidated({ workspaceId: personal.id, accessLost: true }),
  );
  expect(result.current.workspace).toEqual(shared);
  expect(signal?.aborted).toBe(false);
  expect(workspacesApi.listWorkspaces).toHaveBeenCalledOnce();
});

it("при возврате в окно обновляет роль в другом пространстве без сброса текущего", async () => {
  const { result } = mount(personal.id);
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const signal = result.current.contentSignal;
  const changed: Workspace = { ...shared, my_role: "viewer" };
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
    items: [personal, changed],
  });
  act(() => window.dispatchEvent(new Event("focus")));
  await waitFor(() =>
    expect(result.current.workspaces).toEqual([personal, changed]),
  );
  expect(result.current.contentSignal).toBe(signal);
  expect(signal?.aborted).toBe(false);
  expect(result.current.canEdit).toBe(true);
});

it("скрывает непроверенные роли при сбое списка и восстанавливает их после обновления", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  vi.mocked(workspacesApi.listWorkspaces).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  await act(async () => result.current.refresh());
  expect(result.current.workspaces).toEqual([shared]);
  expect(result.current.refreshError).toBeTruthy();
  expect(result.current.canRead).toBe(true);
  await act(async () => result.current.refresh());
  expect(result.current.workspaces).toEqual([personal, shared]);
  expect(result.current.refreshError).toBeNull();
});

it("отменяет доступ, если текущее пространство исчезло между запросами", async () => {
  const { result } = mount();
  await waitFor(() => expect(result.current.canRead).toBe(true));
  const signal = result.current.contentSignal;
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
    items: [personal],
  });
  await act(async () => result.current.refresh());
  expect(signal?.aborted).toBe(true);
  expect(result.current.canRead).toBe(false);
  expect(result.current.fallbackId).toBe(personal.id);
});
