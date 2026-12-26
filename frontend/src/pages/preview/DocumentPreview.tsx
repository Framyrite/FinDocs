import {
  lazy,
  Suspense,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { ApiRequestError, getApiErrorMessage } from "../../api/errors";
import { getPreview, type PreviewInfo } from "../../api/preview";
import type { SourceDetail } from "../../types/api-v1";
import { TextPreview } from "./TextPreview";
import "./preview.css";

const PdfPreview = lazy(async () => ({
  default: (await import("./PdfPreview")).PdfPreview,
}));
interface Props {
  workspaceId: string;
  documentId: string;
  filename: string;
  signal: AbortSignal;
  source?: SourceDetail;
  onClose: () => void;
  onUnavailable?: () => void;
}

export function DocumentPreview(props: Props) {
  if (
    props.signal.aborted ||
    (props.source && props.source.document_id !== props.documentId)
  )
    return null;
  return createPortal(
    <PreviewDialog
      key={JSON.stringify([
        props.workspaceId,
        props.documentId,
        props.source?.id,
        props.source?.run_id,
      ])}
      {...props}
    />,
    document.body,
  );
}

function PreviewDialog({
  workspaceId,
  documentId,
  filename,
  source,
  signal,
  onClose,
  onUnavailable,
}: Props) {
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const [current, setCurrent] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [mode, setMode] = useState<"text" | "pdf_original">("text");
  const [state, setState] = useState<
    | { info: PreviewInfo; signal: AbortSignal }
    | { error: unknown; signal: AbortSignal }
    | null
  >(null);
  const origin = current ? undefined : source;
  const runId = origin?.run_id;
  const close = useEffectEvent(onClose);
  const unavailable = onUnavailable;
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    const abort = () => {
      dialog?.close();
      close();
    };
    signal.addEventListener("abort", abort, { once: true });
    return () => {
      signal.removeEventListener("abort", abort);
      dialog?.close();
    };
  }, [signal]);

  function fail(error: unknown) {
    if (signal.aborted) return;
    setState({ error, signal });
    if (
      error instanceof ApiRequestError &&
      error.code !== "preview_run_expired" &&
      [401, 403, 404, 409, 410].includes(error.status)
    )
      unavailable?.();
  }
  const failed = useEffectEvent(fail);
  const historical = origin?.availability === "reprocessed";
  useEffect(() => {
    const controller = new AbortController();
    const abort = () => controller.abort();
    signal.addEventListener("abort", abort, { once: true });
    if (!signal.aborted)
      void getPreview(workspaceId, documentId, runId, controller.signal).then(
        (info) => {
          if (controller.signal.aborted) return;
          setMode(
            !historical &&
              info.run_status === "active" &&
              info.format === "pdf" &&
              info.modes.includes("pdf_original")
              ? "pdf_original"
              : "text",
          );
          setState({ info, signal });
        },
        (error) => {
          if (!controller.signal.aborted) failed(error);
        },
      );
    return () => {
      abort();
      signal.removeEventListener("abort", abort);
    };
  }, [workspaceId, documentId, runId, signal, attempt, historical]);

  const visible = state?.signal === signal ? state : null;
  const info = visible && "info" in visible ? visible.info : null;
  const error = visible && "error" in visible ? visible.error : null;
  const expired =
    !!origin &&
    error instanceof ApiRequestError &&
    error.status === 404 &&
    error.code === "preview_run_expired";
  const older = info && (historical || info.run_status === "superseded");
  const showQuote = origin && (info || expired);
  return (
    <dialog
      ref={ref}
      className="fd-preview"
      aria-labelledby={title}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <header>
        <h2 id={title}>{filename}</h2>
        {info &&
          info.modes.includes("pdf_original") &&
          info.modes.includes("text") && (
            <div role="group" aria-label="Режим просмотра">
              <button
                type="button"
                aria-pressed={mode === "pdf_original"}
                onClick={() => setMode("pdf_original")}
              >
                PDF
              </button>
              <button
                type="button"
                aria-pressed={mode === "text"}
                onClick={() => setMode("text")}
              >
                Текст
              </button>
            </div>
          )}
        <button
          type="button"
          aria-label="Закрыть предпросмотр"
          onClick={onClose}
        >
          Закрыть
        </button>
      </header>
      <div className="fd-preview-body">
        {(older || expired) && (
          <div className="fd-preview-version">
            <span>
              {expired
                ? "Срок хранения исходной версии истёк."
                : "Документ обновлён после ответа"}
            </span>
            <button
              type="button"
              onClick={() => {
                setState(null);
                setCurrent(true);
                setAttempt((v) => v + 1);
              }}
            >
              Открыть актуальную версию
            </button>
          </div>
        )}
        {showQuote && (
          <aside aria-label="Цитата из ответа">
            <strong>{origin.location_label}</strong>
            <blockquote>{origin.quote}</blockquote>
          </aside>
        )}
        {!visible ? (
          <p role="status">Открываем документ…</p>
        ) : info ? (
          mode === "text" ? (
            <TextPreview
              workspaceId={workspaceId}
              info={info}
              source={origin}
              signal={signal}
              onUnavailable={fail}
            />
          ) : (
            <Suspense
              fallback={<p role="status">Загружаем просмотрщик PDF…</p>}
            >
              <PdfPreview
                workspaceId={workspaceId}
                info={info}
                source={origin}
                signal={signal}
                onUnavailable={fail}
              />
            </Suspense>
          )
        ) : (
          !expired && (
            <div role="alert">
              <p>{getApiErrorMessage(error, "Не удалось открыть документ.")}</p>
              <button
                type="button"
                onClick={() => {
                  setState(null);
                  setAttempt((v) => v + 1);
                }}
              >
                Повторить
              </button>
            </div>
          )
        )}
      </div>
    </dialog>
  );
}
