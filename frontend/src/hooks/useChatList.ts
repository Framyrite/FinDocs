import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { chatsApi } from "../api/chats";
import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import type { Chat, ChatListParams } from "../types/api-v1";

// Cursor хранится внутри пагинации и не является фильтром формы.
export type ChatFilters = Omit<ChatListParams, "cursor">;

interface Scope {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
  params: ChatFilters;
}

interface ListState {
  scope: Scope;
  revision: number;
  chats: Chat[];
  nextCursor: string | null;
  isLoading: boolean;
  isLoadingMore: boolean;
  error: string | null;
  loadMoreError: string | null;
}

interface Context {
  scope: Scope;
  revision: number;
  controller: AbortController;
  busy: boolean;
  nextCursor: string | null;
  loadPage: (cursor?: string) => Promise<void>;
}

function emptyState(
  scope: Scope,
  revision: number,
  loading: boolean,
): ListState {
  return {
    scope,
    revision,
    chats: [],
    nextCursor: null,
    isLoading: loading,
    isLoadingMore: false,
    error: null,
    loadMoreError: null,
  };
}

function mergeChats(current: Chat[], incoming: Chat[]): Chat[] {
  // Сохраняем порядок сервера и одну запись на ID. Устаревшая страница
  // не должна вернуть прежнюю версию заголовка или статуса.
  const chats = new Map(current.map((chat) => [chat.id, chat]));

  for (const chat of incoming) {
    const previous = chats.get(chat.id);

    if (!previous || chat.version >= previous.version) {
      chats.set(chat.id, chat);
    }
  }

  return [...chats.values()];
}

export function useChatList(
  workspaceId: string | null,
  filters: ChatFilters,
  sessionSignal: AbortSignal,
) {
  const query = filters.q?.trim() || undefined;
  const limit = filters.limit ?? 20;
  const status = filters.status ?? "active";

  const scope = useMemo<Scope>(
    () => ({
      workspaceId,
      sessionSignal,
      params: { limit, status, q: query },
    }),
    [workspaceId, sessionSignal, limit, status, query],
  );

  const owner = useRef(scope);

  useLayoutEffect(() => {
    owner.current = scope;
  }, [scope]);

  const active = useRef<Context | null>(null);
  const [revision, setRevision] = useState(0);

  const [state, setState] = useState(() =>
    emptyState(scope, 0, Boolean(workspaceId) && !sessionSignal.aborted),
  );

  useEffect(() => {
    const id = scope.workspaceId;

    if (!id || scope.sessionSignal.aborted) return;

    const controller = new AbortController();

    const context: Context = {
      scope,
      revision,
      controller,
      busy: false,
      nextCursor: null,
      loadPage: async () => {},
    };

    active.current = context;

    const isCurrent = () =>
      active.current === context &&
      owner.current === scope &&
      !controller.signal.aborted &&
      !scope.sessionSignal.aborted;

    const onAbort = () => {
      controller.abort();

      if (active.current === context) {
        active.current = null;
        setState(emptyState(scope, revision, false));
      }
    };

    scope.sessionSignal.addEventListener("abort", onAbort, { once: true });

    context.loadPage = async (cursor?: string) => {
      if (!isCurrent() || context.busy) return;

      context.busy = true;
      const more = cursor !== undefined;

      if (more) {
        setState((previous) => ({
          ...previous,
          isLoadingMore: true,
          loadMoreError: null,
        }));
      } else {
        context.nextCursor = null;
        setState(emptyState(scope, revision, true));
      }

      try {
        const page = await chatsApi.listChats(
          id,
          {
            ...scope.params,
            ...(more ? { cursor } : {}),
          },
          controller.signal,
        );

        if (!isCurrent()) return;

        context.nextCursor = page.next_cursor;

        setState((previous) => ({
          ...emptyState(scope, revision, false),
          chats: mergeChats(more ? previous.chats : [], page.items),
          nextCursor: page.next_cursor,
        }));
      } catch (error) {
        if (!isCurrent()) return;

        // Невалидный курсор следующей страницы запускает один новый список.
        // Ошибка первой страницы остаётся ошибкой, без бесконечных повторов.
        if (
          more &&
          error instanceof ApiRequestError &&
          error.status === 400 &&
          error.code === "invalid_cursor"
        ) {
          context.busy = false;
          await context.loadPage();
          return;
        }

        const message = getApiErrorMessage(
          error,
          more
            ? "Не удалось загрузить ещё чаты. Попробуйте снова."
            : "Не удалось загрузить список чатов. Попробуйте снова.",
        );

        // Потеря доступа не оставляет заголовки предыдущих страниц на экране.
        if (
          error instanceof ApiRequestError &&
          [401, 403, 404].includes(error.status)
        ) {
          context.nextCursor = null;

          setState({
            ...emptyState(scope, revision, false),
            error: message,
          });

          return;
        }

        setState((previous) => ({
          ...previous,
          isLoading: false,
          isLoadingMore: false,
          ...(more ? { loadMoreError: message } : { error: message }),
        }));
      } finally {
        if (isCurrent()) context.busy = false;
      }
    };

    void context.loadPage();

    return () => {
      scope.sessionSignal.removeEventListener("abort", onAbort);
      controller.abort();

      if (active.current === context) active.current = null;
    };
  }, [scope, revision]);

  const loadMore = useCallback(async () => {
    const context = active.current;

    if (
      context?.scope !== scope ||
      context.revision !== revision ||
      owner.current !== scope ||
      context.nextCursor === null
    ) {
      return;
    }

    await context.loadPage(context.nextCursor);
  }, [scope, revision]);

  const reload = useCallback(() => {
    const context = active.current;

    if (
      context?.scope !== scope ||
      owner.current !== scope ||
      scope.sessionSignal.aborted
    ) {
      return;
    }

    context.controller.abort();
    active.current = null;
    setRevision((value) => value + 1);
  }, [scope]);

  // Уже до нового effect скрываем данные старых фильтров, пространства и сессии.
  const visible =
    state.scope === scope &&
    state.revision === revision &&
    !sessionSignal.aborted
      ? state
      : emptyState(
          scope,
          revision,
          Boolean(workspaceId) && !sessionSignal.aborted,
        );

  return {
    chats: visible.chats,
    nextCursor: visible.nextCursor,
    hasMore: visible.nextCursor !== null,
    isLoading: visible.isLoading,
    isLoadingMore: visible.isLoadingMore,
    error: visible.error,
    loadMoreError: visible.loadMoreError,
    loadMore,
    reload,
  };
}
