import {
  getDocument,
  GlobalWorkerOptions,
  PDFDataRangeTransport,
  type PDFDocumentProxy,
} from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.mjs?url";
import { ApiResponseError, requestPdfRange } from "../../api/client";

const chunkSize = 256 * 1024;
GlobalWorkerOptions.workerSrc = workerUrl;

export async function openPdf(
  workspaceId: string,
  documentId: string,
  signal: AbortSignal,
  onUnavailable: (error: unknown) => void,
): Promise<PDFDocumentProxy> {
  const transfers = new AbortController();
  const initial = await requestPdfRange(
    workspaceId,
    documentId,
    0,
    chunkSize,
    signal,
  );
  signal.throwIfAborted();

  // Ошибка Range может произойти как при открытии, так и при перелистывании.
  let loaded = false;
  let destroyed = false;
  let rejectLoad!: (error: unknown) => void;
  const failure = new Promise<never>((_, reject) => {
    rejectLoad = reject;
  });
  class Transport extends PDFDataRangeTransport {
    override abort() {
      transfers.abort();
    }

    override requestDataRange(begin: number, end: number) {
      void requestPdfRange(
        workspaceId,
        documentId,
        begin,
        end,
        transfers.signal,
      )
        .then(({ size, bytes }) => {
          if (transfers.signal.aborted) return;
          if (size !== initial.size) throw new ApiResponseError(206);
          this.onDataRange(begin, bytes);
        })
        .catch((error: unknown) => {
          if (transfers.signal.aborted) return;
          destroy();
          if (loaded) onUnavailable(error);
          else rejectLoad(error);
        });
    }
  }

  // Используем только ядро PDF.js. Скриптовый sandbox и формы не подключаем.
  const options = {
    range: new Transport(initial.size, initial.bytes, true),
    rangeChunkSize: chunkSize,
    disableStream: true,
    disableAutoFetch: true,
    isEvalSupported: false,
    enableXfa: false,
    useWasm: false,
    maxImageSize: 16_000_000,
    canvasMaxAreaInBytes: 64_000_000,
  };
  const task = getDocument(options);

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    signal.removeEventListener("abort", cancel);
    transfers.abort();
    void task.destroy().catch(() => undefined);
  }

  function cancel() {
    if (!loaded) rejectLoad(signal.reason);
    destroy();
  }

  signal.addEventListener("abort", cancel, { once: true });
  try {
    const pdf = await Promise.race([task.promise, failure]);
    signal.throwIfAborted();
    loaded = true;
    return pdf;
  } catch (error) {
    destroy();
    throw error;
  }
}
