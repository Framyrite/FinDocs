import { StrictMode } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import documentPageFixture from "../../../qa/contracts/fixtures/document_page.json";
import { documentsApi } from "../api/documents";
import { workspacesApi } from "../api/workspaces";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import type {
  Workspace,
  WorkspaceListResponse,
  DocumentPage,
} from "../types/api-v1";
import { useDocumentList } from "./useDocumentList";
import { usePersonalWorkspace } from "./usePersonalWorkspace";

vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn(),
    getWorkspace: vi.fn(),
  },
}));

vi.mock("../api/documents", () => ({
  documentsApi: { listDocuments: vi.fn() },
}));

const workspace = workspaceFixture as Workspace;

function updated(
  count: number,
  patch: Partial<Workspace["usage"]> = {},
): Workspace {
  return {
    ...workspace,
    usage: {
      ...workspace.usage,
      document_count: count,
      ...patch,
    },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;

  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });

  return { promise, resolve, reject };
}

function mount() {
  const session = new AbortController();

  const hook = renderHook(
    (props: { id: string | null; signal: AbortSignal }) =>
      usePersonalWorkspace(props.id, props.signal),
    {
      initialProps: {
        id: workspace.id as string | null,
        signal: session.signal,
      },
    },
  );

  return { ...hook, session };
}

async function loaded(result: {
  current: ReturnType<typeof usePersonalWorkspace>;
}) {
  await waitFor(() => expect(result.current.isLoading).toBe(false));
}

beforeEach(() => {
  vi.resetAllMocks();

  vi.mocked(documentsApi.listDocuments).mockResolvedValue(
    documentPageFixture as DocumentPage,
  );
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspace],
  });
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspace);
});

afterEach(cleanup);

it("находит личное пространство из сессии и получает актуальные квоты отдельным GET", async () => {
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
    items: [
      {
        ...workspace,
        id: "shared-workspace",
        kind: "shared",
      },
      workspace,
    ],
  });

  const { result } = mount();

  expect(result.current.isLoading).toBe(true);
  expect(result.current.workspace).toBeNull();

  await loaded(result);

  expect(result.current.workspace).toEqual(workspace);
  expect(result.current.canRead).toBe(true);
  expect(result.current.canUpload).toBe(true);

  expect(workspacesApi.getWorkspace).toHaveBeenCalledWith(
    workspace.id,
    expect.any(AbortSignal),
  );

  expect(result.current.remainingDocuments).toBe(
    workspace.usage.document_limit - workspace.usage.document_count,
  );
});

it("при отсутствии личного пространства не выбирает другое и не запрашивает его детали", async () => {
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
    items: [{ ...workspace, id: "another" }],
  });

  const { result } = mount();

  await loaded(result);

  expect(result.current.workspace).toBeNull();
  expect(result.current.error).toContain("Личное пространство недоступно");
  expect(result.current.canRead).toBe(false);
  expect(workspacesApi.getWorkspace).not.toHaveBeenCalled();
});

it.each([{ kind: "shared" }, { my_role: "viewer" }] as const)(
  "не принимает некорректную запись личного пространства: %j",
  async (patch) => {
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
      items: [{ ...workspace, ...patch }],
    });

    const { result } = mount();

    await loaded(result);

    expect(result.current.error).toContain("некорректный ответ");
    expect(workspacesApi.getWorkspace).not.toHaveBeenCalled();
  },
);

it.each([
  { id: "another" },
  { kind: "shared" },
  { my_role: "editor" },
] as const)(
  "не принимает детали другого пространства или неверные права: %j",
  async (patch) => {
    vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce({
      ...workspace,
      ...patch,
    });

    const { result } = mount();

    await loaded(result);

    expect(result.current.workspace).toBeNull();
    expect(result.current.canUpload).toBe(false);
    expect(result.current.error).toContain("некорректный ответ");
  },
);

it("использует лимиты сервера, а не фиксированные значения frontend", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce(
    updated(2, {
      document_limit: 7,
      storage_bytes: 90,
      storage_limit_bytes: 100,
    }),
  );

  const { result } = mount();

  await loaded(result);

  expect(result.current.remainingDocuments).toBe(5);
  expect(result.current.remainingStorageBytes).toBe(10);
  expect(result.current.canUpload).toBe(true);
});

it.each([
  { document_count: 7, document_limit: 7 },
  { storage_bytes: 100, storage_limit_bytes: 100 },
  { document_count: 8, document_limit: 7 },
])("не разрешает новую загрузку при исчерпанной квоте: %j", async (usage) => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce(
    updated(1, usage),
  );

  const { result } = mount();

  await loaded(result);

  expect(result.current.canUpload).toBe(false);
  expect(result.current.remainingDocuments).toBeGreaterThanOrEqual(0);
  expect(result.current.remainingStorageBytes).toBeGreaterThanOrEqual(0);
});

it.each(["archived", "pending_deletion"] as const)(
  "учитывает ограничения состояния %s",
  async (status) => {
    vi.mocked(workspacesApi.getWorkspace).mockResolvedValueOnce({
      ...workspace,
      status,
    });

    const { result } = mount();

    await loaded(result);

    expect(result.current.canUpload).toBe(false);
    expect(result.current.canRead).toBe(status === "archived");
  },
);

it("ошибка начальной загрузки позволяет повторить проверку без параллельных повторов", async () => {
  vi.mocked(workspacesApi.listWorkspaces).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const { result } = mount();

  await loaded(result);

  expect(result.current.error).toContain("Не удалось связаться");

  act(() => {
    result.current.reload();
    result.current.reload();
  });

  await loaded(result);

  expect(workspacesApi.listWorkspaces).toHaveBeenCalledTimes(2);
  expect(result.current.error).toBeNull();
});

it("обновляет квоты без очистки доступного пространства и повторной загрузки списка", async () => {
  const pending = deferred<Workspace>();
  const { result } = mount();

  await loaded(result);

  vi.mocked(workspacesApi.getWorkspace).mockReturnValueOnce(pending.promise);

  let refresh!: Promise<void>;

  act(() => {
    refresh = result.current.refresh();
  });

  expect(result.current.isRefreshing).toBe(true);
  expect(result.current.workspace).toEqual(workspace);

  await act(async () => {
    pending.resolve(updated(2));
    await refresh;
  });

  expect(result.current.workspace?.usage.document_count).toBe(2);
  expect(result.current.isRefreshing).toBe(false);
  expect(workspacesApi.listWorkspaces).toHaveBeenCalledTimes(1);
});

it("событие во время обновления квот требует следующего GET, а не параллельного запроса", async () => {
  const pending = deferred<Workspace>();
  const { result } = mount();

  await loaded(result);

  vi.mocked(workspacesApi.getWorkspace)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(updated(3));

  let first!: Promise<void>;
  let second!: Promise<void>;

  act(() => {
    first = result.current.refresh();
  });

  await waitFor(() =>
    expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(2),
  );

  act(() => {
    second = result.current.refresh();
  });

  expect(second).toBe(first);
  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(2);

  await act(async () => {
    pending.resolve(updated(2));
    await Promise.all([first, second]);
  });

  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(3);
  expect(result.current.workspace?.usage.document_count).toBe(3);
});

it("новое обновление после завершения предыдущего не теряется", async () => {
  const { result } = mount();

  await loaded(result);

  vi.mocked(workspacesApi.getWorkspace)
    .mockResolvedValueOnce(updated(2))
    .mockResolvedValueOnce(updated(3));

  await act(async () => {
    await result.current.refresh();
    await result.current.refresh();
  });

  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(3);
  expect(result.current.workspace?.usage.document_count).toBe(3);
});

it("сбой обновления квот не превращает уже успешную загрузку в ошибку отправки", async () => {
  const { result } = mount();

  await loaded(result);

  vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  await act(async () => {
    await expect(result.current.refresh()).resolves.toBeUndefined();
  });

  expect(result.current.workspace).toEqual(workspace);
  expect(result.current.error).toBeNull();
  expect(result.current.refreshError).toContain("Не удалось связаться");
  expect(result.current.isRefreshing).toBe(false);
});

it.each([403, 404])(
  "при HTTP %s во время обновления убирает старые данные пространства",
  async (status) => {
    const { result } = mount();

    await loaded(result);

    vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
      new ApiRequestError(
        status,
        status === 403 ? "forbidden" : "workspace_not_found",
        "Пространство недоступно.",
        {
          code: status === 403 ? "forbidden" : "workspace_not_found",
        },
      ),
    );

    await act(async () => result.current.refresh());

    expect(result.current.workspace).toBeNull();
    expect(result.current.canRead).toBe(false);
    expect(result.current.error).toBe("Пространство недоступно.");
  },
);

it("при смене пользователя отменяет запрос и игнорирует его запоздавший ответ", async () => {
  const pending = deferred<Workspace>();

  vi.mocked(workspacesApi.getWorkspace).mockReturnValueOnce(pending.promise);

  const { result, session } = mount();

  await waitFor(() => expect(workspacesApi.getWorkspace).toHaveBeenCalled());

  const signal = vi.mocked(workspacesApi.getWorkspace).mock.calls[0][1];

  act(() => session.abort());

  expect(signal?.aborted).toBe(true);
  expect(result.current.workspace).toBeNull();
  expect(result.current.isLoading).toBe(false);

  await act(async () => pending.resolve(workspace));

  expect(result.current.workspace).toBeNull();

  await act(async () => result.current.refresh());
  act(() => result.current.reload());

  expect(workspacesApi.listWorkspaces).toHaveBeenCalledTimes(1);
});

it("смена пространства не показывает старые квоты и не принимает старый refresh", async () => {
  const pending = deferred<Workspace>();

  const other: Workspace = {
    ...workspace,
    id: "other-workspace",
    usage: {
      ...workspace.usage,
      document_count: 5,
    },
  };

  const { result, rerender, session } = mount();

  await loaded(result);

  vi.mocked(workspacesApi.getWorkspace)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(other);

  let request!: Promise<void>;

  act(() => {
    request = result.current.refresh();
  });

  await waitFor(() =>
    expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(2),
  );

  const oldSignal = vi.mocked(workspacesApi.getWorkspace).mock.calls[1][1];

  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce({
    items: [other],
  });

  rerender({ id: other.id, signal: session.signal });

  expect(result.current.workspace).toBeNull();
  expect(oldSignal?.aborted).toBe(true);

  await loaded(result);

  await act(async () => {
    pending.resolve(updated(99));
    await request;
  });

  expect(result.current.workspace).toEqual(other);
});

it("без пространства и при уже отменённой сессии не делает запросов", () => {
  const session = new AbortController();

  const { result, rerender } = renderHook(
    ({ id }: { id: string | null }) => usePersonalWorkspace(id, session.signal),
    {
      initialProps: { id: null as string | null },
    },
  );

  expect(result.current.isLoading).toBe(false);

  session.abort();
  rerender({ id: workspace.id });

  expect(workspacesApi.listWorkspaces).not.toHaveBeenCalled();
  expect(result.current.remainingDocuments).toBeNull();
});

it("размонтирование отменяет запрос и не запускает отложенное обновление", async () => {
  const { result, unmount } = mount();

  await loaded(result);

  const refresh = result.current.refresh;
  const signal = vi.mocked(workspacesApi.getWorkspace).mock.calls[0][1];

  unmount();

  expect(signal?.aborted).toBe(true);

  await act(async () => refresh());

  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(1);
});

it("StrictMode не запрашивает детали по устаревшему ответу списка", async () => {
  const pending = deferred<WorkspaceListResponse>();

  vi.mocked(workspacesApi.listWorkspaces)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce({ items: [workspace] });

  const session = new AbortController();

  const { result } = renderHook(
    () => usePersonalWorkspace(workspace.id, session.signal),
    { wrapper: StrictMode },
  );

  await loaded(result);

  await act(async () => pending.resolve({ items: [workspace] }));

  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(1);
  expect(result.current.workspace).toEqual(workspace);
});

// Та же композиция будет использоваться экраном библиотеки.
function mountLibrary() {
  const session = new AbortController();

  return renderHook(() => {
    const personal = usePersonalWorkspace(workspace.id, session.signal);

    const documents = useDocumentList(
      personal.canRead && personal.workspace ? personal.workspace.id : null,
      {},
      session.signal,
    );

    return { personal, documents };
  });
}

it("начинает загрузку документов только после подтверждения личного пространства", async () => {
  const pending = deferred<Workspace>();

  vi.mocked(workspacesApi.getWorkspace).mockReturnValueOnce(pending.promise);

  const { result } = mountLibrary();

  await waitFor(() => expect(workspacesApi.getWorkspace).toHaveBeenCalled());

  expect(documentsApi.listDocuments).not.toHaveBeenCalled();

  await act(async () => pending.resolve(workspace));

  await waitFor(() =>
    expect(result.current.documents.documents).toHaveLength(1),
  );

  await act(async () => result.current.personal.refresh());

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("потеря доступа к пространству очищает список документов и отменяет его запросы", async () => {
  const { result } = mountLibrary();

  await waitFor(() =>
    expect(result.current.documents.documents).toHaveLength(1),
  );

  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];

  vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(
    new ApiRequestError(404, "workspace_not_found", "Пространство недоступно."),
  );

  await act(async () => result.current.personal.refresh());

  expect(result.current.documents.documents).toEqual([]);
  expect(signal?.aborted).toBe(true);
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});
