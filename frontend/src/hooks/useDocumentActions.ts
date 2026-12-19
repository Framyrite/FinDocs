import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { documentsApi } from "../api/documents";
import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import type { Document, Workspace } from "../types/api-v1";
import { getUploadFileError } from "../utils/upload-validation";
import { saveFile } from "../utils/save-file";

interface Options {
  workspace: Workspace | null;
  sessionSignal: AbortSignal;
  onUploaded: (document: Document) => void;
  onUnavailable: (documentId: string) => void;
  reloadDocuments: () => void;
  refreshWorkspace: () => Promise<void>;
}

interface Scope {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
}

interface ActionState {
  scope: Scope;
  uploading: boolean;
  deletingIds: string[];
  downloadingIds: string[];
  errors: Record<string, string>;
  notice: string | null;
  syncError: string | null;
}

interface Context {
  scope: Scope;
  closed: boolean;
  requests: Map<string, AbortController>;
}

const abortError = () => new DOMException("Действие отменено", "AbortError");

function emptyState(scope: Scope): ActionState {
  return {
    scope,
    uploading: false,
    deletingIds: [],
    downloadingIds: [],
    errors: {},
    notice: null,
    syncError: null,
  };
}

export function useDocumentActions(options: Options) {
  const workspaceId =
    options.workspace && options.workspace.status !== "pending_deletion"
      ? options.workspace.id
      : null;

  const scope = useMemo(
    () => ({
      workspaceId,
      sessionSignal: options.sessionSignal,
    }),
    [workspaceId, options.sessionSignal],
  );

  const latest = useRef(options);

  useLayoutEffect(() => {
    latest.current = options;
  }, [options]);

  const active = useRef<Context | null>(null);
  const [state, setState] = useState(() => emptyState(scope));

  const isCurrent = useCallback((context: Context) => {
    const current = latest.current;

    return (
      active.current === context &&
      !context.closed &&
      !context.scope.sessionSignal.aborted &&
      current.sessionSignal === context.scope.sessionSignal &&
      current.workspace?.id === context.scope.workspaceId &&
      current.workspace.status !== "pending_deletion"
    );
  }, []);

  const publish = useCallback(
    (
      context: Context,
      change: (previous: ActionState) => Partial<ActionState> = () => ({}),
    ) => {
      if (!isCurrent(context)) return;

      const keys = [...context.requests.keys()];

      setState((previous) => {
        const base =
          previous.scope === context.scope
            ? previous
            : emptyState(context.scope);

        return {
          ...base,
          ...change(base),
          uploading: keys.includes("upload"),
          deletingIds: keys
            .filter((key) => key.startsWith("delete:"))
            .map((key) => key.slice(7)),
          downloadingIds: keys
            .filter((key) => key.startsWith("download:"))
            .map((key) => key.slice(9)),
        };
      });
    },
    [isCurrent],
  );

  useEffect(() => {
    if (!scope.workspaceId || scope.sessionSignal.aborted) return;

    const context: Context = {
      scope,
      closed: false,
      requests: new Map(),
    };

    active.current = context;

    const stop = () => {
      context.closed = true;

      for (const controller of context.requests.values()) {
        controller.abort();
      }

      context.requests.clear();

      if (active.current === context) active.current = null;
    };

    const onAbort = () => {
      stop();
      setState(emptyState(scope));
    };

    scope.sessionSignal.addEventListener("abort", onAbort, {
      once: true,
    });

    return () => {
      scope.sessionSignal.removeEventListener("abort", onAbort);
      stop();
    };
  }, [scope]);

  const getContext = useCallback(() => {
    const context = active.current;

    if (context?.scope !== scope || !isCurrent(context)) {
      throw abortError();
    }

    return context;
  }, [scope, isCurrent]);

  const requestIsCurrent = useCallback(
    (context: Context, key: string, controller: AbortController) =>
      isCurrent(context) &&
      context.requests.get(key) === controller &&
      !controller.signal.aborted,
    [isCurrent],
  );

  const finish = useCallback(
    (context: Context, key: string, controller: AbortController) => {
      if (context.requests.get(key) !== controller) return;

      context.requests.delete(key);
      publish(context);
    },
    [publish],
  );

  const followUp = useCallback(
    (context: Context, changed?: () => void) => {
      const observe = (callback: () => void) => {
        if (!isCurrent(context)) return;

        const failed = () =>
          publish(context, () => ({
            syncError:
              "Не удалось обновить данные библиотеки. Обновите страницу.",
          }));

        try {
          void Promise.resolve(callback()).catch(failed);
        } catch {
          failed();
        }
      };

      if (changed) observe(changed);

      observe(() => latest.current.reloadDocuments());
      observe(() => latest.current.refreshWorkspace());
    },
    [isCurrent, publish],
  );

  const upload = useCallback(
    async (file: File): Promise<void> => {
      const context = getContext();
      const workspace = latest.current.workspace;

      if (
        !workspace ||
        workspace.status !== "active" ||
        workspace.my_role === "viewer"
      ) {
        throw new Error("Загрузка в это пространство недоступна.");
      }

      const invalid = getUploadFileError(file);
      if (invalid) throw new Error(invalid);

      if (workspace.usage.document_count >= workspace.usage.document_limit) {
        throw new Error("Достигнут лимит документов в пространстве.");
      }

      if (
        workspace.usage.storage_bytes + file.size >
        workspace.usage.storage_limit_bytes
      ) {
        throw new Error("Недостаточно места в пространстве.");
      }

      if (context.requests.has("upload")) {
        throw new Error("Дождитесь завершения загрузки.");
      }

      const controller = new AbortController();
      context.requests.set("upload", controller);

      publish(context, () => ({ syncError: null }));

      try {
        const document = await documentsApi.uploadDocument(
          workspace.id,
          file,
          controller.signal,
        );

        if (!requestIsCurrent(context, "upload", controller)) {
          throw abortError();
        }

        // После принятия файла ошибки обновления интерфейса не меняют результат POST.
        followUp(context, () => latest.current.onUploaded(document));
      } catch (error) {
        if (!requestIsCurrent(context, "upload", controller)) {
          throw abortError();
        }

        if (
          (error instanceof DOMException || error instanceof Error) &&
          error.name === "AbortError"
        ) {
          throw error;
        }

        if (
          error instanceof ApiRequestError &&
          [403, 409].includes(error.status)
        ) {
          followUp(context);
        }

        throw new Error(
          getApiErrorMessage(
            error,
            "Не удалось загрузить файл. Попробуйте снова.",
          ),
          { cause: error },
        );
      } finally {
        finish(context, "upload", controller);
      }
    },
    [getContext, requestIsCurrent, followUp, finish, publish],
  );

  const documentProblem = useCallback(
    (context: Context, document: Document) => {
      if (document.workspace_id !== context.scope.workspaceId) {
        return "Документ недоступен в этом пространстве.";
      }

      if (document.format !== "txt") {
        return "Поддерживаются только файлы TXT.";
      }

      return null;
    },
    [],
  );

  // Вызывается интерфейсом только после подтверждения удаления.
  const remove = useCallback(
    async (document: Document): Promise<boolean> => {
      let context: Context;

      try {
        context = getContext();
      } catch {
        return false;
      }

      const problem =
        documentProblem(context, document) ||
        (latest.current.workspace?.status !== "active"
          ? "Удаление в этом пространстве недоступно."
          : null) ||
        (latest.current.workspace?.my_role === "viewer"
          ? "Удаление этого файла недоступно."
          : null) ||
        (!document.can_delete ? "Удаление этого файла недоступно." : null);

      if (problem) {
        publish(context, (previous) => ({
          errors: {
            ...previous.errors,
            [document.id]: problem,
          },
        }));
        return false;
      }

      const key = `delete:${document.id}`;
      if (context.requests.has(key)) return false;

      // Не сохраняем запоздавший оригинал файла, который пользователь удаляет.
      const downloadKey = `download:${document.id}`;

      context.requests.get(downloadKey)?.abort();
      context.requests.delete(downloadKey);

      const controller = new AbortController();
      context.requests.set(key, controller);

      publish(context, (previous) => ({
        errors: {
          ...previous.errors,
          [document.id]: "",
        },
        notice: null,
      }));

      try {
        await documentsApi.deleteDocument(
          document.workspace_id,
          document.id,
          controller.signal,
        );

        if (!requestIsCurrent(context, key, controller)) return false;

        followUp(context, () => latest.current.onUnavailable(document.id));

        return true;
      } catch (error) {
        if (!requestIsCurrent(context, key, controller)) return false;

        if (error instanceof ApiRequestError && error.status === 404) {
          publish(context, () => ({
            notice: "Документ уже удалён или больше недоступен.",
          }));

          followUp(context, () => latest.current.onUnavailable(document.id));
        } else {
          publish(context, (previous) => ({
            errors: {
              ...previous.errors,
              [document.id]: getApiErrorMessage(
                error,
                "Не удалось удалить файл. Попробуйте снова.",
              ),
            },
          }));

          if (error instanceof ApiRequestError && error.status === 403) {
            followUp(context);
          }
        }

        return false;
      } finally {
        finish(context, key, controller);
      }
    },
    [getContext, documentProblem, publish, requestIsCurrent, followUp, finish],
  );

  const download = useCallback(
    async (document: Document): Promise<boolean> => {
      let context: Context;

      try {
        context = getContext();
      } catch {
        return false;
      }

      const problem = documentProblem(context, document);

      if (problem) {
        publish(context, (previous) => ({
          errors: {
            ...previous.errors,
            [document.id]: problem,
          },
        }));
        return false;
      }

      const key = `download:${document.id}`;

      if (
        context.requests.has(key) ||
        context.requests.has(`delete:${document.id}`)
      ) {
        return false;
      }

      const controller = new AbortController();
      context.requests.set(key, controller);

      publish(context, (previous) => ({
        errors: {
          ...previous.errors,
          [document.id]: "",
        },
      }));

      try {
        const file = await documentsApi.getOriginal(
          document.workspace_id,
          document.id,
          controller.signal,
        );

        if (!requestIsCurrent(context, key, controller)) return false;

        saveFile(file.blob, file.filename, controller.signal);
        return true;
      } catch (error) {
        if (!requestIsCurrent(context, key, controller)) return false;

        // Отсутствие оригинала (blob_not_found) не означает удаление записи.
        // Только подтверждённый document_not_found инвалидирует документ.
        if (
          error instanceof ApiRequestError &&
          error.status === 404 &&
          error.code === "document_not_found"
        ) {
          publish(context, () => ({
            notice: "Документ уже удалён или больше недоступен.",
          }));

          followUp(context, () => latest.current.onUnavailable(document.id));
        } else {
          publish(context, (previous) => ({
            errors: {
              ...previous.errors,
              [document.id]: getApiErrorMessage(
                error,
                "Не удалось скачать файл. Попробуйте снова.",
              ),
            },
          }));
        }

        return false;
      } finally {
        finish(context, key, controller);
      }
    },
    [getContext, documentProblem, publish, requestIsCurrent, followUp, finish],
  );

  const visible =
    state.scope === scope && !scope.sessionSignal.aborted
      ? state
      : emptyState(scope);

  return {
    uploading: visible.uploading,
    deletingIds: visible.deletingIds,
    downloadingIds: visible.downloadingIds,
    errors: visible.errors,
    notice: visible.notice,
    syncError: visible.syncError,
    upload,
    remove,
    download,
  };
}
