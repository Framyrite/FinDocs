import { subscribeWorkspaceInvalidation } from "../workspaces/workspace-events";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { workspacesApi } from "../api/workspaces";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../api/errors";
import type { Workspace } from "../types/api-v1";

interface Scope {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
}

interface WorkspaceState {
  scope: Scope;
  revision: number;
  workspace: Workspace | null;
  isLoading: boolean;
  isRefreshing: boolean;
  error: string | null;
  refreshError: string | null;
  workspaces: Workspace[];
  fallbackId: string | null;
  contentSignal: AbortSignal | null;
  contentVersion: number;
}

interface RequestContext {
  scope: Scope;
  controller: AbortController;
  content: AbortController;
  workspace: Workspace | null;
  refreshRequested: boolean;
  refreshPromise: Promise<void> | null;
  refresh: () => Promise<void>;
}

function emptyState(scope: Scope, revision: number): WorkspaceState {
  return {
    scope,
    revision,
    workspace: null,
    isLoading: Boolean(scope.workspaceId) && !scope.sessionSignal.aborted,
    isRefreshing: false,
    error: null,
    refreshError: null,
    workspaces: [],
    fallbackId: null,
    contentSignal: null,
    contentVersion: 0,
  };
}

function expected(
  workspace: Workspace,
  id: string,
  personalOnly: boolean,
): boolean {
  return (
    workspace.id === id &&
    (!personalOnly ||
      (workspace.kind === "personal" && workspace.my_role === "owner")) &&
    (workspace.status !== "pending_deletion" || workspace.my_role === "owner")
  );
}

// Список приходит с сервера. Недоступное пространство не создаём и не подменяем локальным.
function fallback(items: Workspace[], excluded: string): string | null {
  const available = items.filter(
    (item) => item.id !== excluded && item.status !== "pending_deletion",
  );
  return (
    (available.find((item) => item.kind === "personal") ?? available[0])?.id ??
    null
  );
}

export function useWorkspace(
  workspaceId: string | null,
  sessionSignal: AbortSignal,
  personalOnly = false,
) {
  const scope = useMemo(
    () => ({ workspaceId, sessionSignal }),
    [workspaceId, sessionSignal],
  );

  const [revision, setRevision] = useState(0);
  const [state, setState] = useState(() => emptyState(scope, 0));
  const active = useRef<RequestContext | null>(null);

  useEffect(() => {
    const requestedWorkspace = scope.workspaceId;
    if (!requestedWorkspace || scope.sessionSignal.aborted) return;

    const controller = new AbortController();
    const context: RequestContext = {
      scope,
      controller,
      content: new AbortController(),
      workspace: null,
      refreshRequested: false,
      refreshPromise: null,
      refresh: async () => {},
    };

    active.current = context;

    const isCurrent = () =>
      active.current === context &&
      !controller.signal.aborted &&
      !scope.sessionSignal.aborted;

    const onSessionAbort = () => {
      controller.abort();
      context.content.abort();
      context.workspace = null;
      context.refreshRequested = false;

      if (active.current === context) {
        active.current = null;
        setState({
          ...emptyState(scope, revision),
          isLoading: false,
        });
      }
    };

    scope.sessionSignal.addEventListener("abort", onSessionAbort, {
      once: true,
    });

    const readWorkspace = async (): Promise<Workspace> => {
      const workspace = await workspacesApi.getWorkspace(
        requestedWorkspace,
        controller.signal,
      );

      if (!expected(workspace, requestedWorkspace, personalOnly)) {
        throw new ApiResponseError(200);
      }

      return workspace;
    };

    const load = async () => {
      try {
        const list = await workspacesApi.listWorkspaces(controller.signal);
        if (!isCurrent()) return;

        const entry = list.items.find((item) => item.id === requestedWorkspace);

        if (!entry) {
          setState({
            ...emptyState(scope, revision),
            isLoading: false,
            workspaces: list.items,
            fallbackId: personalOnly
              ? null
              : fallback(list.items, requestedWorkspace),
            error: personalOnly
              ? "Личное пространство недоступно. Обновите страницу или войдите снова."
              : "Пространство недоступно. Выберите другое или повторите загрузку.",
          });
          return;
        }

        if (!expected(entry, requestedWorkspace, personalOnly)) {
          throw new ApiResponseError(200);
        }

        setState((previous) => ({ ...previous, workspaces: list.items }));
        const workspace = await readWorkspace();
        if (!isCurrent()) return;

        context.workspace = workspace;

        setState({
          ...emptyState(scope, revision),
          workspace,
          workspaces: list.items.map((item) =>
            item.id === workspace.id ? workspace : item,
          ),
          contentSignal: context.content.signal,
          isLoading: false,
        });
      } catch (error) {
        if (!isCurrent()) return;

        context.content.abort();
        if (
          !personalOnly &&
          error instanceof ApiRequestError &&
          [403, 404].includes(error.status)
        ) {
          try {
            const list = await workspacesApi.listWorkspaces(controller.signal);
            if (!isCurrent()) return;
            setState({
              ...emptyState(scope, revision),
              isLoading: false,
              workspaces: list.items,
              fallbackId: fallback(list.items, requestedWorkspace),
              error: "Пространство больше недоступно.",
            });
            return;
          } catch {
            /* Показываем ошибку с явным повтором ниже. */
          }
        }
        if (!isCurrent()) return;
        setState((previous) => ({
          ...emptyState(scope, revision),
          workspaces:
            previous.scope === scope && previous.revision === revision
              ? previous.workspaces
              : [],
          isLoading: false,
          error: getApiErrorMessage(
            error,
            "Не удалось загрузить пространство. Попробуйте снова.",
          ),
        }));
      }
    };

    context.refresh = () => {
      if (!isCurrent() || !context.workspace) return Promise.resolve();

      context.refreshRequested = true;

      if (context.refreshPromise) return context.refreshPromise;

      setState((previous) => ({
        ...previous,
        isRefreshing: true,
        refreshError: null,
      }));

      // Последовательные обновления: событие во время GET требует ещё одного GET.
      // Квоты берём с сервера, не вычисляем их изменение по размеру файла.
      context.refreshPromise = Promise.resolve().then(async () => {
        try {
          while (isCurrent() && context.workspace && context.refreshRequested) {
            context.refreshRequested = false;

            try {
              const workspace = await readWorkspace();
              if (!isCurrent()) return;

              const permissionsChanged =
                context.workspace?.status !== workspace.status ||
                context.workspace?.my_role !== workspace.my_role;
              if (permissionsChanged) {
                context.content.abort();
                context.content = new AbortController();
              }
              context.workspace = workspace;

              setState((previous) => ({
                ...previous,
                workspace,
                workspaces: previous.workspaces.map((item) =>
                  item.id === workspace.id ? workspace : item,
                ),
                contentSignal: context.content.signal,
                contentVersion:
                  previous.contentVersion + (permissionsChanged ? 1 : 0),
                error: null,
                refreshError: null,
              }));

              if (!personalOnly) {
                // Проверяем все роли одним запросом. Сбой списка не отменяет
                // уже подтверждённые права в открытом пространстве.
                try {
                  const list = await workspacesApi.listWorkspaces(
                    controller.signal,
                  );
                  if (!isCurrent()) return;
                  if (!list.items.some((item) => item.id === workspace.id)) {
                    context.content.abort();
                    context.workspace = null;
                    setState({
                      ...emptyState(scope, revision),
                      isLoading: false,
                      workspaces: list.items,
                      fallbackId: fallback(list.items, requestedWorkspace),
                      error: "Пространство больше недоступно.",
                    });
                    return;
                  }
                  setState((previous) => ({
                    ...previous,
                    workspaces: list.items.map((item) =>
                      item.id === workspace.id ? workspace : item,
                    ),
                  }));
                } catch (error) {
                  if (!isCurrent()) return;
                  setState((previous) => ({
                    ...previous,
                    workspaces: [workspace],
                    refreshError: getApiErrorMessage(
                      error,
                      "Не удалось обновить список пространств. Попробуйте снова.",
                    ),
                  }));
                }
              }
            } catch (error) {
              if (!isCurrent()) return;

              const inaccessible =
                error instanceof ApiResponseError ||
                (error instanceof ApiRequestError &&
                  [401, 403, 404].includes(error.status));

              const message = getApiErrorMessage(
                error,
                "Не удалось обновить квоты. Попробуйте снова.",
              );

              if (inaccessible) {
                context.workspace = null;
                context.content.abort();
                context.refreshRequested = false;

                setState({
                  ...emptyState(scope, revision),
                  isLoading: false,
                  error: message,
                });
                if (!personalOnly) {
                  try {
                    const list = await workspacesApi.listWorkspaces(
                      controller.signal,
                    );
                    if (!isCurrent()) return;
                    setState((previous) => ({
                      ...previous,
                      workspaces: list.items,
                      fallbackId: fallback(list.items, requestedWorkspace),
                    }));
                  } catch {
                    // Устаревший список не используем как подтверждение доступа.
                  }
                }
              } else {
                // Файл уже мог быть принят: сбой квот не должен заставлять
                // очередь повторно отправлять успешно загруженный файл.
                setState((previous) => ({
                  ...previous,
                  refreshError: message,
                }));
              }
            }
          }
        } finally {
          context.refreshPromise = null;

          if (isCurrent()) {
            setState((previous) => ({
              ...previous,
              isRefreshing: false,
            }));
          }
        }
      });

      return context.refreshPromise;
    };

    const unsubscribe = personalOnly
      ? () => {}
      : subscribeWorkspaceInvalidation((event) => {
          if (event.workspaceId !== requestedWorkspace || !isCurrent()) return;
          if (event.accessLost) {
            // Сразу скрываем старые документы и отменяем их запросы, затем проверяем список.
            controller.abort();
            context.content.abort();
            active.current = null;
            setRevision((value) => value + 1);
          } else if (context.workspace) {
            void context.refresh();
          }
        });

    const revalidate = () => {
      if (!document.hidden && context.workspace) void context.refresh();
    };
    if (!personalOnly) {
      window.addEventListener("focus", revalidate);
      document.addEventListener("visibilitychange", revalidate);
    }
    void load();

    return () => {
      unsubscribe();
      window.removeEventListener("focus", revalidate);
      document.removeEventListener("visibilitychange", revalidate);
      scope.sessionSignal.removeEventListener("abort", onSessionAbort);
      controller.abort();
      context.content.abort();
      context.workspace = null;
      context.refreshRequested = false;

      if (active.current === context) active.current = null;
    };
  }, [scope, revision, personalOnly]);

  const reload = useCallback(() => {
    const context = active.current;

    if (context?.scope !== scope || sessionSignal.aborted) return;

    context.controller.abort();
    context.content.abort();
    active.current = null;
    setRevision((value) => value + 1);
  }, [scope, sessionSignal]);

  const refresh = useCallback(() => {
    const context = active.current;

    return context?.scope === scope ? context.refresh() : Promise.resolve();
  }, [scope]);

  // Уже на первом рендере нового владельца старые квоты недоступны интерфейсу.
  const visible =
    state.scope === scope &&
    state.revision === revision &&
    !sessionSignal.aborted
      ? state
      : emptyState(scope, revision);

  const workspace = visible.workspace;

  const remainingDocuments = workspace
    ? Math.max(
        0,
        workspace.usage.document_limit - workspace.usage.document_count,
      )
    : null;

  const remainingStorageBytes = workspace
    ? Math.max(
        0,
        workspace.usage.storage_limit_bytes - workspace.usage.storage_bytes,
      )
    : null;

  return {
    workspace,
    isLoading: visible.isLoading,
    isRefreshing: visible.isRefreshing,
    error: visible.error,
    refreshError: visible.refreshError,

    canRead: Boolean(workspace && workspace.status !== "pending_deletion"),

    workspaces: visible.workspaces,
    fallbackId: visible.fallbackId,
    contentSignal: visible.contentSignal,
    contentVersion: visible.contentVersion,
    canEdit: Boolean(
      workspace &&
      workspace.status === "active" &&
      workspace.my_role !== "viewer",
    ),

    canUpload: Boolean(
      workspace &&
      workspace.status === "active" &&
      workspace.my_role !== "viewer" &&
      remainingDocuments !== null &&
      remainingDocuments > 0 &&
      remainingStorageBytes !== null &&
      remainingStorageBytes > 0,
    ),

    remainingDocuments,
    remainingStorageBytes,
    reload,
    refresh,
  };
}
