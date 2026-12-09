import { StrictMode } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import fixture from "../../../qa/contracts/fixtures/chat.json";
import { chatsApi } from "../api/chats";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import type { Chat, ChatPage } from "../types/api-v1";
import { useChatList, type ChatFilters } from "./useChatList";

vi.mock("../api/chats", () => ({
  chatsApi: { listChats: vi.fn() },
}));

const workspaceId = fixture.workspace_id;

function chat(id = "first", version = 1): Chat {
  return { ...(fixture as Chat), id, version };
}

function page(items = [chat()], next_cursor: string | null = null): ChatPage {
  return { items, next_cursor };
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

function mount(filters: ChatFilters = {}) {
  const session = new AbortController();

  const initialProps = {
    workspaceId: workspaceId as string | null,
    filters,
    signal: session.signal,
  };

  const hook = renderHook(
    (props: typeof initialProps) =>
      useChatList(props.workspaceId, props.filters, props.signal),
    { initialProps },
  );

  return { ...hook, session, initialProps };
}

async function loaded(result: { current: ReturnType<typeof useChatList> }) {
  await waitFor(() => expect(result.current.isLoading).toBe(false));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(chatsApi.listChats).mockResolvedValue(page());
});

afterEach(cleanup);

it("загружает активные чаты без курсора", async () => {
  const { result } = mount();

  expect(result.current.isLoading).toBe(true);
  await loaded(result);

  expect(result.current.chats).toEqual([chat()]);
  expect(result.current.hasMore).toBe(false);

  const [id, params, signal] = vi.mocked(chatsApi.listChats).mock.calls[0];

  expect(id).toBe(workspaceId);
  expect(params).toEqual({ limit: 20, status: "active", q: undefined });
  expect(params).not.toHaveProperty("cursor");
  expect(signal?.aborted).toBe(false);
});

it("объединяет страницы без дублей, сохраняя новую ручную версию и порядок сервера", async () => {
  const manual = {
    ...chat("first", 3),
    title: "Я задала название",
    title_source: "user" as const,
  };

  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([manual], "opaque+/=="))
    .mockResolvedValueOnce(
      page([{ ...chat("first", 2), title: "Старое название" }, chat("second")]),
    );

  const { result } = mount();
  await loaded(result);

  await act(async () => result.current.loadMore());

  expect(result.current.chats).toEqual([manual, chat("second")]);
  expect(result.current.hasMore).toBe(false);
  expect(vi.mocked(chatsApi.listChats).mock.calls[1][1]?.cursor).toBe(
    "opaque+/==",
  );
});

it("не создаёт параллельные запросы следующей страницы", async () => {
  const next = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([chat()], "next"))
    .mockReturnValueOnce(next.promise);

  const { result } = mount();
  await loaded(result);

  let pending!: Promise<void>;

  act(() => {
    pending = result.current.loadMore();
    void result.current.loadMore();
  });

  expect(result.current.isLoadingMore).toBe(true);
  expect(chatsApi.listChats).toHaveBeenCalledTimes(2);

  await act(async () => {
    next.resolve(page([chat("second")]));
    await pending;
  });

  expect(result.current.chats).toHaveLength(2);
});

it("сохраняет страницы при сетевом сбое и повторяет тот же курсор", async () => {
  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([chat()], "next"))
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce(page([chat("second")]));

  const { result } = mount();
  await loaded(result);

  await act(async () => result.current.loadMore());

  expect(result.current.chats).toEqual([chat()]);
  expect(result.current.loadMoreError).toContain("Не удалось связаться");
  expect(result.current.hasMore).toBe(true);

  await act(async () => result.current.loadMore());

  expect(result.current.loadMoreError).toBeNull();
  expect(result.current.chats).toHaveLength(2);
  expect(vi.mocked(chatsApi.listChats).mock.calls[2][1]?.cursor).toBe("next");
});

it("invalid_cursor перечитывает первую страницу, а её ошибка не создаёт цикл повторов", async () => {
  const invalid = new ApiRequestError(
    400,
    "invalid_cursor",
    "Курсор недействителен.",
    { code: "invalid_cursor" },
  );

  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([chat()], "old"))
    .mockRejectedValueOnce(invalid)
    .mockRejectedValueOnce(invalid);

  const { result } = mount();
  await loaded(result);

  await act(async () => result.current.loadMore());

  expect(chatsApi.listChats).toHaveBeenCalledTimes(3);
  expect(vi.mocked(chatsApi.listChats).mock.calls[2][1]).not.toHaveProperty(
    "cursor",
  );
  expect(result.current.chats).toEqual([]);
  expect(result.current.error).toBe("Курсор недействителен.");
  expect(result.current.hasMore).toBe(false);
});

it("после ошибки первоначальной загрузки разрешает явный повтор", async () => {
  vi.mocked(chatsApi.listChats).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const { result } = mount();
  await loaded(result);

  expect(result.current.error).toBeTruthy();

  act(() => {
    result.current.reload();
    result.current.reload();
  });

  await loaded(result);

  expect(chatsApi.listChats).toHaveBeenCalledTimes(2);
  expect(result.current.error).toBeNull();
  expect(result.current.chats).toEqual([chat()]);
});

it("одинаковые значения фильтров не вызывают новый GET", async () => {
  const { result, rerender, initialProps } = mount({ q: "  договор  " });
  await loaded(result);

  rerender({
    ...initialProps,
    filters: { q: "договор", status: "active", limit: 20 },
  });

  expect(chatsApi.listChats).toHaveBeenCalledTimes(1);
});

it("поиск и архив сбрасывают страницы и отменяют старую загрузку", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([{ ...chat("archived"), status: "archived" }]));

  const { result, rerender, initialProps } = mount();
  const signal = vi.mocked(chatsApi.listChats).mock.calls[0][2];

  rerender({
    ...initialProps,
    filters: { q: "  договор  ", status: "archived" },
  });

  expect(signal?.aborted).toBe(true);
  await loaded(result);

  expect(vi.mocked(chatsApi.listChats).mock.calls[1][1]).toEqual({
    q: "договор",
    status: "archived",
    limit: 20,
  });

  await act(async () => old.resolve(page([chat("stale")])));

  expect(result.current.chats.map((item) => item.id)).toEqual(["archived"]);
});

it("смена фильтра во время loadMore не возвращает строки прежней выборки", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([chat()], "next"))
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([chat("found")]));

  const { result, rerender, initialProps } = mount();
  await loaded(result);

  let pending!: Promise<void>;

  act(() => {
    pending = result.current.loadMore();
  });

  const signal = vi.mocked(chatsApi.listChats).mock.calls[1][2];

  rerender({ ...initialProps, filters: { q: "новый" } });
  await loaded(result);

  expect(signal?.aborted).toBe(true);

  await act(async () => {
    old.resolve(page([chat("old-page")]));
    await pending;
  });

  expect(result.current.chats.map((item) => item.id)).toEqual(["found"]);
});

it("переключение пространства игнорирует запоздавший ответ", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([]));

  const { result, rerender, initialProps } = mount();
  const signal = vi.mocked(chatsApi.listChats).mock.calls[0][2];

  rerender({ ...initialProps, workspaceId: "another" });
  await loaded(result);

  expect(signal?.aborted).toBe(true);

  await act(async () => old.resolve(page([chat("private-old")])));

  expect(result.current.chats).toEqual([]);
});

it("новая сессия того же пространства не наследует список или курсор", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([]));

  const { result, rerender, initialProps } = mount();
  const signal = vi.mocked(chatsApi.listChats).mock.calls[0][2];

  rerender({ ...initialProps, signal: new AbortController().signal });
  await loaded(result);

  await act(async () => old.resolve(page([chat("private-old")], "old-cursor")));

  expect(signal?.aborted).toBe(true);
  expect(result.current.chats).toEqual([]);
  expect(result.current.hasMore).toBe(false);
});

it("отмена сессии очищает список, отменяет запрос и блокирует повтор", async () => {
  const next = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockResolvedValueOnce(page([chat()], "next"))
    .mockReturnValueOnce(next.promise);

  const { result, session } = mount();
  await loaded(result);

  let pending!: Promise<void>;

  act(() => {
    pending = result.current.loadMore();
  });

  const signal = vi.mocked(chatsApi.listChats).mock.calls[1][2];

  act(() => session.abort());

  expect(result.current.chats).toEqual([]);
  expect(signal?.aborted).toBe(true);

  await act(async () => {
    next.resolve(page([chat("late")]));
    await pending;
    await result.current.loadMore();
  });

  act(() => result.current.reload());

  expect(chatsApi.listChats).toHaveBeenCalledTimes(2);
  expect(result.current.chats).toEqual([]);
});

it.each([401, 403, 404])(
  "HTTP %s на следующей странице убирает ранее загруженные заголовки",
  async (status) => {
    vi.mocked(chatsApi.listChats)
      .mockResolvedValueOnce(page([chat()], "next"))
      .mockRejectedValueOnce(
        new ApiRequestError(status, "Недоступно", "Чаты недоступны."),
      );

    const { result } = mount();
    await loaded(result);

    await act(async () => result.current.loadMore());

    expect(result.current.chats).toEqual([]);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.error).toBe("Чаты недоступны.");
  },
);

it("до определения пространства не делает запросов", async () => {
  const signal = new AbortController().signal;

  const { result, rerender } = renderHook(
    ({ id }: { id: string | null }) => useChatList(id, {}, signal),
    { initialProps: { id: null as string | null } },
  );

  expect(result.current.isLoading).toBe(false);

  await act(async () => result.current.loadMore());
  act(() => result.current.reload());

  expect(chatsApi.listChats).not.toHaveBeenCalled();

  rerender({ id: workspaceId });
  await loaded(result);

  expect(chatsApi.listChats).toHaveBeenCalledTimes(1);
});

it("размонтирование отменяет запрос и не запускает отложенные повторы", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats).mockReturnValueOnce(old.promise);

  const { result, unmount } = mount();
  const retry = result.current.reload;
  const signal = vi.mocked(chatsApi.listChats).mock.calls[0][2];

  unmount();

  expect(signal?.aborted).toBe(true);

  await act(async () => old.resolve(page()));
  act(() => retry());

  expect(chatsApi.listChats).toHaveBeenCalledTimes(1);
});

it("StrictMode не принимает результат отменённого первого запуска", async () => {
  const old = deferred<ChatPage>();

  vi.mocked(chatsApi.listChats)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([chat("current")]));

  const signal = new AbortController().signal;

  const { result } = renderHook(() => useChatList(workspaceId, {}, signal), {
    wrapper: StrictMode,
  });

  await loaded(result);

  expect(vi.mocked(chatsApi.listChats).mock.calls[0][2]?.aborted).toBe(true);

  await act(async () => old.resolve(page([chat("stale")])));

  expect(result.current.chats.map((item) => item.id)).toEqual(["current"]);
});
