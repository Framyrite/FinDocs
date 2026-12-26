import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { documentsApi } from "../api/documents";
import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import type { Document, DocumentListParams } from "../types/api-v1";

// Cursor принадлежит пагинации, а не форме фильтров.
export type DocumentFilters = Omit<DocumentListParams, "cursor">;

interface Scope {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
  params: DocumentFilters;
}

interface ListState {
  scope: Scope;
  revision: number;
  documents: Document[];
  total: number;
  nextCursor: string | null;
  isLoading: boolean;
  isLoadingMore: boolean;
  error: string | null;
  loadMoreError: string | null;
}

interface RequestContext {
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
  isLoading: boolean,
): ListState {
  return {
    scope,
    revision,
    documents: [],
    total: 0,
    nextCursor: null,
    isLoading,
    isLoadingMore: false,
    error: null,
    loadMoreError: null,
  };
}

// Страницы могут пересекаться. Сохраняем один документ на ID
// и не подменяем уже полученную версию более старой.
function mergeDocuments(current: Document[], incoming: Document[]): Document[] {
  const documents = new Map(current.map((document) => [document.id, document]));

  for (const document of incoming) {
    const previous = documents.get(document.id);

    if (!previous || document.version >= previous.version) {
      documents.set(document.id, document);
    }
  }

  return [...documents.values()];
}

export function useDocumentList(
  workspaceId: string | null,
  filters: DocumentFilters,
  sessionSignal: AbortSignal,
) {
  // Одинаковые значения фильтров не вызывают запрос из-за нового объекта props.
  const scope = useMemo<Scope>(
    () => ({
      workspaceId,
      sessionSignal,
      params: {
        limit: filters.limit ?? 50,
        format: filters.format,
        folder_id: filters.folder_id,
        q: filters.q,
        status: filters.status,
        created_from: filters.created_from,
        created_to: filters.created_to,
        sort: filters.sort ?? "created_at",
        order: filters.order ?? "desc",
      },
    }),
    [
      workspaceId,
      sessionSignal,
      filters.limit,
      filters.format,
      filters.folder_id,
      filters.q,
      filters.status,
      filters.created_from,
      filters.created_to,
      filters.sort,
      filters.order,
    ],
  );

  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<ListState>(() =>
    emptyState(scope, 0, Boolean(workspaceId) && !sessionSignal.aborted),
  );

  const active = useRef<RequestContext | null>(null);

  useEffect(() => {
    const requestedWorkspace = scope.workspaceId;
    if (!requestedWorkspace || scope.sessionSignal.aborted) return;

    const controller = new AbortController();
    const context: RequestContext = {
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
      !controller.signal.aborted &&
      !scope.sessionSignal.aborted;

    const onSessionAbort = () => {
      controller.abort();

      if (active.current === context) {
        active.current = null;
        setState(emptyState(scope, revision, false));
      }
    };

    scope.sessionSignal.addEventListener("abort", onSessionAbort, {
      once: true,
    });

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
        const page = await documentsApi.listDocuments(
          requestedWorkspace,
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
          documents: mergeDocuments(more ? previous.documents : [], page.items),
          total: page.total,
          nextCursor: page.next_cursor,
        }));
      } catch (error) {
        if (!isCurrent()) return;

        // Только устаревший курсор следующей страницы: начинаем новый список.
        // Повторная ошибка первой страницы показывается без цикла повторов.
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
            ? "Не удалось загрузить ещё документы. Попробуйте снова."
            : "Не удалось загрузить список документов. Попробуйте снова.",
        );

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
      scope.sessionSignal.removeEventListener("abort", onSessionAbort);
      controller.abort();

      if (active.current === context) active.current = null;
    };
  }, [scope, revision]);

  const loadMore = useCallback(async () => {
    const context = active.current;

    if (
      context?.scope !== scope ||
      context.revision !== revision ||
      context.nextCursor === null
    )
      return;

    await context.loadPage(context.nextCursor);
  }, [scope, revision]);

  const reload = useCallback(() => {
    const context = active.current;

    if (context?.scope !== scope || scope.sessionSignal.aborted) return;

    context.controller.abort();
    active.current = null;
    setRevision((value) => value + 1);
  }, [scope]);

  // До выполнения effect уже не показываем данные другого пространства,
  // предыдущих фильтров или отменённой сессии.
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
    documents: visible.documents,
    total: visible.total,
    nextCursor: visible.nextCursor,
    isLoading: visible.isLoading,
    isLoadingMore: visible.isLoadingMore,
    error: visible.error,
    loadMoreError: visible.loadMoreError,
    hasMore: visible.nextCursor !== null,
    loadMore,
    reload,
  };
}
