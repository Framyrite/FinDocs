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
import type { Document } from "../types/api-v1";

const POLL_INTERVAL_MS = 2000;

interface Options {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
  onDocument: (document: Document) => void;
  onUnavailable: (documentId: string) => void;
}

interface Scope {
  workspaceId: string | null;
  sessionSignal: AbortSignal;
}

interface Known {
  version: number;
  terminal: boolean;
}

interface Job {
  id: string;
  controller: AbortController;
  timer: number | null;
  busy: boolean;
}

interface Context {
  scope: Scope;
  closed: boolean;
  jobs: Map<string, Job>;
  known: Map<string, Known>;
  unavailable: Set<string>;
  errors: Map<string, string>;
  syncError: string | null;
  observe: (documents: readonly Document[]) => void;
  forget: (id: string) => void;
  retry: (id: string) => void;
}

interface Snapshot {
  scope: Scope;
  errors: Record<string, string>;
  syncError: string | null;
}

const isTerminal = (doc: Document) =>
  doc.status === "error" ||
  (doc.status === "ready" &&
    doc.operation?.state !== "queued" &&
    doc.operation?.state !== "running");

export function useDocumentPolling(options: Options) {
  const scope = useMemo(
    () => ({
      workspaceId: options.workspaceId,
      sessionSignal: options.sessionSignal,
    }),
    [options.workspaceId, options.sessionSignal],
  );

  const latest = useRef(options);

  useLayoutEffect(() => {
    latest.current = options;
  }, [options]);

  const active = useRef<Context | null>(null);

  const [snapshot, setSnapshot] = useState<Snapshot>(() => ({
    scope,
    errors: {},
    syncError: null,
  }));

  useEffect(() => {
    const workspaceId = scope.workspaceId;

    if (!workspaceId || scope.sessionSignal.aborted) return;

    const context: Context = {
      scope,
      closed: false,
      jobs: new Map(),
      known: new Map(),
      unavailable: new Set(),
      errors: new Map(),
      syncError: null,
      observe: () => {},
      forget: () => {},
      retry: () => {},
    };

    active.current = context;

    const isCurrent = () =>
      active.current === context &&
      !context.closed &&
      !scope.sessionSignal.aborted &&
      latest.current.workspaceId === workspaceId &&
      latest.current.sessionSignal === scope.sessionSignal;

    const isJobCurrent = (job: Job) =>
      isCurrent() &&
      context.jobs.get(job.id) === job &&
      !job.controller.signal.aborted;

    const publish = () => {
      if (isCurrent())
        setSnapshot({
          scope,
          errors: Object.fromEntries(context.errors),
          syncError: context.syncError,
        });
    };

    const stopJob = (id: string) => {
      const job = context.jobs.get(id);

      if (!job) return;

      if (job.timer !== null) window.clearTimeout(job.timer);

      job.controller.abort();
      context.jobs.delete(id);
    };

    const stop = () => {
      context.closed = true;

      for (const id of context.jobs.keys()) stopJob(id);

      context.known.clear();
      context.unavailable.clear();
      context.errors.clear();

      if (active.current === context) active.current = null;
    };

    const onSessionAbort = () => {
      stop();
      setSnapshot({ scope, errors: {}, syncError: null });
    };

    scope.sessionSignal.addEventListener("abort", onSessionAbort, {
      once: true,
    });

    context.forget = (id) => {
      if (!isCurrent()) return;

      // Удалённый файл нельзя вернуть старой страницей или поздним ответом GET.
      context.unavailable.add(id);
      context.known.delete(id);
      stopJob(id);

      if (context.errors.delete(id)) publish();
    };

    const pause = (job: Job, message: string) => {
      if (!isJobCurrent(job)) return;

      job.busy = false;
      context.errors.set(job.id, message);
      publish();
    };

    const run = async (job: Job) => {
      if (!isJobCurrent(job) || job.busy) return;

      job.busy = true;
      job.timer = null;

      let document: Document;

      try {
        document = await documentsApi.getDocument(
          workspaceId,
          job.id,
          job.controller.signal,
        );
      } catch (error) {
        if (!isJobCurrent(job)) return;

        if (error instanceof ApiRequestError && error.status === 404) {
          context.forget(job.id);

          try {
            await latest.current.onUnavailable(job.id);
          } catch {
            if (isCurrent()) {
              context.syncError =
                "Документ недоступен. Не удалось обновить библиотеку. Обновите страницу.";

              publish();
            }
          }
        } else {
          // Сетевой сбой не меняет status/error_code самого документа.
          pause(
            job,
            getApiErrorMessage(
              error,
              "Не удалось обновить статус. Попробуйте снова.",
            ),
          );
        }

        return;
      }

      if (!isJobCurrent(job)) return;

      const previous = context.known.get(job.id);

      if (!previous || document.version >= previous.version) {
        context.known.set(job.id, {
          version: document.version,
          terminal: isTerminal(document),
        });

        try {
          await latest.current.onDocument(document);
        } catch {
          pause(job, "Не удалось обновить данные документа. Попробуйте снова.");
          return;
        }
      }

      if (!isJobCurrent(job)) return;

      const known = context.known.get(job.id);

      if (!known || known.terminal) {
        stopJob(job.id);

        if (context.errors.delete(job.id)) publish();

        return;
      }

      job.busy = false;

      // Следующий GET начинается после завершения предыдущего, а не по setInterval.
      job.timer = window.setTimeout(() => {
        void run(job);
      }, POLL_INTERVAL_MS);
    };

    const start = (id: string) => {
      if (!isCurrent() || context.unavailable.has(id)) return;

      stopJob(id);

      const job: Job = {
        id,
        controller: new AbortController(),
        timer: null,
        busy: false,
      };

      context.jobs.set(id, job);

      if (context.errors.delete(id)) publish();

      void run(job);
    };

    context.observe = (documents) => {
      if (!isCurrent()) return;

      for (const document of documents) {
        if (
          document.workspace_id !== workspaceId ||
          context.unavailable.has(document.id)
        )
          continue;

        const previous = context.known.get(document.id);

        if (previous && document.version < previous.version) continue;

        if (
          previous &&
          previous.terminal &&
          document.version === previous.version &&
          !isTerminal(document)
        )
          continue;

        context.known.set(document.id, {
          version: document.version,
          terminal: isTerminal(document),
        });

        if (isTerminal(document)) {
          stopJob(document.id);

          if (context.errors.delete(document.id)) publish();
        } else if (!context.jobs.has(document.id)) {
          start(document.id);
        }
      }
    };

    context.retry = (id) => {
      // Ручной повтор только при ошибке проверки. POST reprocess в Alpha не вызываем.
      if (isCurrent() && context.errors.has(id) && context.known.has(id))
        start(id);
    };

    return () => {
      scope.sessionSignal.removeEventListener("abort", onSessionAbort);
      stop();
    };
  }, [scope]);

  const observe = useCallback(
    (documents: readonly Document[]) => {
      const context = active.current;

      if (context?.scope === scope) context.observe(documents);
    },
    [scope],
  );

  const forget = useCallback(
    (id: string) => {
      const context = active.current;

      if (context?.scope === scope) context.forget(id);
    },
    [scope],
  );

  const retry = useCallback(
    (id: string) => {
      const context = active.current;

      if (context?.scope === scope) context.retry(id);
    },
    [scope],
  );

  const visible: Pick<Snapshot, "errors" | "syncError"> =
    snapshot.scope === scope && !scope.sessionSignal.aborted
      ? snapshot
      : { errors: {}, syncError: null };

  return {
    pollingErrors: visible.errors,
    syncError: visible.syncError,
    observe,
    forget,
    retry,
  };
}
