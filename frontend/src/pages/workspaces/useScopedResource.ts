import { useEffect, useMemo, useState } from "react";

// Запрос принадлежит конкретному ресурсу, версии загрузки и сигналу доступа.
// До ответа нового запроса старые данные не отображаются.
export function useScopedResource<T>(
  id: string,
  signal: AbortSignal,
  revision: number,
  load: (id: string, signal: AbortSignal) => Promise<T>,
  enabled = true,
) {
  const scope = useMemo(
    () => ({ id, signal, revision, load, enabled }),
    [id, signal, revision, load, enabled],
  );
  const [result, setResult] = useState<{
    scope: typeof scope;
    data: T | null;
    failure: unknown;
  } | null>(null);
  useEffect(() => {
    if (!scope.enabled || scope.signal.aborted) return;
    const controller = new AbortController();
    const abort = () => controller.abort();
    scope.signal.addEventListener("abort", abort);
    void scope
      .load(scope.id, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted)
          setResult({ scope, data, failure: null });
      })
      .catch((failure) => {
        if (!controller.signal.aborted)
          setResult({ scope, data: null, failure });
      });
    return () => {
      abort();
      scope.signal.removeEventListener("abort", abort);
    };
  }, [scope]);
  const current =
    result?.scope === scope && !signal.aborted && enabled ? result : null;
  return {
    data: current?.data ?? null,
    failure: current?.failure ?? null,
    loading: enabled && !signal.aborted && !current,
  };
}
