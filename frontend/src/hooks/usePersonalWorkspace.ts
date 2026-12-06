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
}

interface RequestContext {
  scope: Scope;
  controller: AbortController;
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
  };
}

// Нельзя заменить личное пространство первым доступным shared-пространством.
function isExpectedPersonal(workspace: Workspace, id: string): boolean {
  return (
    workspace.id === id &&
    workspace.kind === "personal" &&
    workspace.my_role === "owner"
  );
}

export function usePersonalWorkspace(
  workspaceId: string | null,
  sessionSignal: AbortSignal,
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

      if (!isExpectedPersonal(workspace, requestedWorkspace)) {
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
            error:
              "Личное пространство недоступно. Обновите страницу или войдите снова.",
          });
          return;
        }

        if (!isExpectedPersonal(entry, requestedWorkspace)) {
          throw new ApiResponseError(200);
        }

        const workspace = await readWorkspace();
        if (!isCurrent()) return;

        context.workspace = workspace;

        setState({
          ...emptyState(scope, revision),
          workspace,
          isLoading: false,
        });
      } catch (error) {
        if (!isCurrent()) return;

        setState({
          ...emptyState(scope, revision),
          isLoading: false,
          error: getApiErrorMessage(
            error,
            "Не удалось загрузить личное пространство. Попробуйте снова.",
          ),
        });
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

              context.workspace = workspace;

              setState((previous) => ({
                ...previous,
                workspace,
                error: null,
                refreshError: null,
              }));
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
                context.refreshRequested = false;

                setState({
                  ...emptyState(scope, revision),
                  isLoading: false,
                  error: message,
                });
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

    void load();

    return () => {
      scope.sessionSignal.removeEventListener("abort", onSessionAbort);
      controller.abort();
      context.workspace = null;
      context.refreshRequested = false;

      if (active.current === context) active.current = null;
    };
  }, [scope, revision]);

  const reload = useCallback(() => {
    const context = active.current;

    if (context?.scope !== scope || sessionSignal.aborted) return;

    context.controller.abort();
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

    canUpload: Boolean(
      workspace &&
      workspace.status === "active" &&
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
