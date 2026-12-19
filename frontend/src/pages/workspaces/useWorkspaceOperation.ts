import { useEffect, useRef, useState } from "react";
import { ApiRequestError } from "../../api/errors";

// Контроллер привязан к экрану и подтверждённому сервером доступу.
// Смена пространства/роли отменяет запрос; поздний результат не обновляет новый экран.
export function useWorkspaceOperation(
  signal: AbortSignal,
  refresh: (signal: AbortSignal) => Promise<void>,
) {
  const active = useRef<AbortController | null>(null);
  const mounted = useRef(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    mounted.current = true;
    const abort = () => active.current?.abort();
    signal.addEventListener("abort", abort);
    return () => {
      mounted.current = false;
      abort();
      signal.removeEventListener("abort", abort);
    };
  }, [signal]);
  async function run(
    operation: (requestSignal: AbortSignal) => Promise<unknown>,
    success = "Изменения сохранены.",
    refreshMetadata = true,
  ): Promise<boolean> {
    if (!mounted.current || signal.aborted || active.current) return false;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setFailure(null);
    setNotice("");
    const current = () =>
      mounted.current &&
      !signal.aborted &&
      !controller.signal.aborted &&
      active.current === controller;
    try {
      await operation(controller.signal);
      if (!current()) return false;
      if (refreshMetadata) await refresh(controller.signal);
      if (!current()) return false;
      setNotice(success);
      return true;
    } catch (error) {
      if (!current()) return false;
      // Обновляем версию, но не повторяем изменение без нового подтверждения.
      if (
        error instanceof ApiRequestError &&
        error.code === "version_conflict"
      ) {
        try {
          await refresh(controller.signal);
        } catch {
          /* Сохраняем исходную ошибку конфликта и запрещаем автоматический повтор. */
        }
      }
      if (current()) setFailure(error);
      return false;
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (mounted.current && !signal.aborted) setBusy(false);
      }
    }
  }
  function clearFeedback() {
    setFailure(null);
    setNotice("");
  }
  return { busy, failure, notice, run, clearFeedback };
}
