import { StrictMode } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "../api/documents";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import type { Document, DocumentPage } from "../types/api-v1";
import { useDocumentList, type DocumentFilters } from "./useDocumentList";

vi.mock("../api/documents", () => ({
  documentsApi: { listDocuments: vi.fn() },
}));

const workspaceId = documentFixture.workspace_id;

function doc(id = "first", version = 1): Document {
  return { ...(documentFixture as Document), id, version };
}

function page(
  items = [doc()],
  next_cursor: string | null = null,
  total = items.length,
): DocumentPage {
  return { items, next_cursor, total };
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

function mount(filters: DocumentFilters = {}) {
  const session = new AbortController();

  const hook = renderHook(
    (props: {
      workspaceId: string | null;
      filters: DocumentFilters;
      signal: AbortSignal;
    }) => useDocumentList(props.workspaceId, props.filters, props.signal),
    {
      initialProps: {
        workspaceId: workspaceId as string | null,
        filters,
        signal: session.signal,
      },
    },
  );

  return { ...hook, session };
}

async function loaded(result: { current: ReturnType<typeof useDocumentList> }) {
  await waitFor(() => expect(result.current.isLoading).toBe(false));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page());
});

afterEach(cleanup);

it("загружает первую страницу без курсора и показывает total", async () => {
  const { result } = mount();

  expect(result.current.isLoading).toBe(true);

  await loaded(result);

  expect(result.current.documents.map((item) => item.id)).toEqual(["first"]);
  expect(result.current.total).toBe(1);
  expect(result.current.hasMore).toBe(false);

  const [id, params, signal] = vi.mocked(documentsApi.listDocuments).mock
    .calls[0];

  expect(id).toBe(workspaceId);
  expect(params).toMatchObject({
    limit: 50,
    sort: "created_at",
    order: "desc",
  });
  expect(params).not.toHaveProperty("cursor");
  expect(signal?.aborted).toBe(false);
});

it("объединяет страницы без дублей и не заменяет документ старой версией", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc("first", 3)], "opaque+/cursor==", 2))
    .mockResolvedValueOnce(page([doc("first", 2), doc("second")], null, 2));

  const { result } = mount();

  await loaded(result);
  await act(async () => result.current.loadMore());

  expect(
    result.current.documents.map((item) => [item.id, item.version]),
  ).toEqual([
    ["first", 3],
    ["second", 1],
  ]);
  expect(result.current.hasMore).toBe(false);
  expect(vi.mocked(documentsApi.listDocuments).mock.calls[1][1]?.cursor).toBe(
    "opaque+/cursor==",
  );
});

it("блокирует параллельную загрузку следующей страницы", async () => {
  const next = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc()], "next", 2))
    .mockReturnValueOnce(next.promise);

  const { result } = mount();

  await loaded(result);

  let request!: Promise<void>;

  act(() => {
    request = result.current.loadMore();
    void result.current.loadMore();
  });

  expect(result.current.isLoadingMore).toBe(true);
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(2);

  await act(async () => {
    next.resolve(page([doc("second")], null, 2));
    await request;
  });

  expect(result.current.documents).toHaveLength(2);
});

it("ошибка следующей страницы сохраняет список и позволяет повторить тот же cursor", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc()], "next", 2))
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce(page([doc("second")], null, 2));

  const { result } = mount();

  await loaded(result);
  await act(async () => result.current.loadMore());

  expect(result.current.documents).toHaveLength(1);
  expect(result.current.error).toBeNull();
  expect(result.current.loadMoreError).toContain("Не удалось связаться");

  await act(async () => result.current.loadMore());

  expect(result.current.documents).toHaveLength(2);
  expect(result.current.loadMoreError).toBeNull();
  expect(
    vi
      .mocked(documentsApi.listDocuments)
      .mock.calls.slice(1)
      .map((call) => call[1]?.cursor),
  ).toEqual(["next", "next"]);
});

it.each([
  { q: "договор" },
  { status: "ready" },
  { created_from: "2026-12-01T00:00:00Z" },
  { created_to: "2026-12-06T23:59:59Z" },
  { sort: "filename" },
  { order: "asc" },
  { limit: 25 },
] satisfies DocumentFilters[])(
  "смена фильтра сбрасывает cursor: %j",
  async (filters) => {
    vi.mocked(documentsApi.listDocuments).mockResolvedValueOnce(
      page([doc()], "old-cursor", 2),
    );

    const { result, rerender, session } = mount();

    await loaded(result);

    rerender({ workspaceId, filters, signal: session.signal });

    await loaded(result);

    expect(documentsApi.listDocuments).toHaveBeenCalledTimes(2);
    expect(
      vi.mocked(documentsApi.listDocuments).mock.calls[1][1],
    ).not.toHaveProperty("cursor");
    expect(
      vi.mocked(documentsApi.listDocuments).mock.calls[1][1],
    ).toMatchObject(filters);
  },
);

it("поздняя страница старого фильтра не дописывается в новый список", async () => {
  const old = deferred<DocumentPage>();
  const fresh = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc()], "old-cursor", 2))
    .mockReturnValueOnce(old.promise)
    .mockReturnValueOnce(fresh.promise);

  const { result, rerender, session } = mount();

  await loaded(result);

  let oldRequest!: Promise<void>;

  act(() => {
    oldRequest = result.current.loadMore();
  });

  const oldSignal = vi.mocked(documentsApi.listDocuments).mock.calls[1][2];

  rerender({
    workspaceId,
    filters: { q: "новое" },
    signal: session.signal,
  });

  expect(result.current.documents).toEqual([]);
  expect(oldSignal?.aborted).toBe(true);

  await act(async () => fresh.resolve(page([doc("fresh")])));

  await act(async () => {
    old.resolve(page([doc("stale")]));
    await oldRequest;
  });

  expect(result.current.documents.map((item) => item.id)).toEqual(["fresh"]);
});

it("новый объект с теми же фильтрами не вызывает повторный запрос", async () => {
  const { result, rerender, session } = mount({ q: "договор" });

  await loaded(result);

  rerender({
    workspaceId,
    filters: { q: "договор" },
    signal: session.signal,
  });

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("invalid_cursor следующей страницы начинает новый список без смешивания страниц", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc("old")], "expired", 2))
    .mockRejectedValueOnce(
      new ApiRequestError(400, "invalid_cursor", "Курсор недействителен.", {
        code: "invalid_cursor",
      }),
    )
    .mockResolvedValueOnce(page([doc("fresh")]));

  const { result } = mount();

  await loaded(result);
  await act(async () => result.current.loadMore());

  expect(result.current.documents.map((item) => item.id)).toEqual(["fresh"]);
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(3);
  expect(
    vi.mocked(documentsApi.listDocuments).mock.calls[2][1],
  ).not.toHaveProperty("cursor");
});

it("ошибка первой страницы не запускает бесконечные повторы; reload позволяет повторить", async () => {
  vi.mocked(documentsApi.listDocuments).mockRejectedValueOnce(
    new ApiRequestError(400, "invalid_cursor", "Курсор недействителен.", {
      code: "invalid_cursor",
    }),
  );

  const { result } = mount();

  await loaded(result);

  expect(result.current.error).toBe("Курсор недействителен.");
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);

  act(() => {
    result.current.reload();
    result.current.reload();
  });

  await loaded(result);

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(2);
  expect(result.current.error).toBeNull();
});

it("смена пространства скрывает старый список и отменяет его запрос", async () => {
  const old = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(
      page([
        {
          ...doc("new-workspace"),
          workspace_id: "other-workspace",
        },
      ]),
    );

  const { result, rerender, session } = mount();
  const oldSignal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];

  rerender({
    workspaceId: "other-workspace",
    filters: {},
    signal: session.signal,
  });

  expect(result.current.documents).toEqual([]);
  expect(oldSignal?.aborted).toBe(true);

  await loaded(result);
  await act(async () => old.resolve(page([doc("old-workspace")])));

  expect(result.current.documents.map((item) => item.id)).toEqual([
    "new-workspace",
  ]);
});

it("отмена сессии очищает список, отменяет запрос и игнорирует запоздавший ответ", async () => {
  const next = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([doc()], "next", 2))
    .mockReturnValueOnce(next.promise);

  const { result, session } = mount();

  await loaded(result);

  let request!: Promise<void>;

  act(() => {
    request = result.current.loadMore();
  });

  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[1][2];

  act(() => session.abort());

  expect(result.current.documents).toEqual([]);
  expect(result.current.isLoading).toBe(false);
  expect(signal?.aborted).toBe(true);

  await act(async () => {
    next.resolve(page([doc("stale")]));
    await request;
  });

  await act(async () => result.current.loadMore());
  act(() => result.current.reload());

  expect(result.current.documents).toEqual([]);
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(2);
});

it("до определения пространства не делает запросов", async () => {
  const session = new AbortController();

  const { result, rerender } = renderHook(
    ({ id }: { id: string | null }) => useDocumentList(id, {}, session.signal),
    {
      initialProps: { id: null as string | null },
    },
  );

  expect(result.current.documents).toEqual([]);
  expect(result.current.isLoading).toBe(false);
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();

  rerender({ id: workspaceId });

  await loaded(result);

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("размонтирование отменяет запрос и не запускает новые", async () => {
  const pending = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments).mockReturnValueOnce(pending.promise);

  const { result, unmount } = mount();
  const reload = result.current.reload;
  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];

  unmount();

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(page()));
  act(() => reload());

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("StrictMode не принимает ответ отменённого первого запуска", async () => {
  const old = deferred<DocumentPage>();

  vi.mocked(documentsApi.listDocuments)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([doc("current")]));

  const session = new AbortController();

  const { result } = renderHook(
    () => useDocumentList(workspaceId, {}, session.signal),
    { wrapper: StrictMode },
  );

  await loaded(result);

  expect(vi.mocked(documentsApi.listDocuments).mock.calls[0][2]?.aborted).toBe(
    true,
  );

  await act(async () => old.resolve(page([doc("stale")])));

  expect(result.current.documents.map((item) => item.id)).toEqual(["current"]);
});
