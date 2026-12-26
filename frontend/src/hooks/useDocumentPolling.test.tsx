import { StrictMode, useEffect } from "react";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "../api/documents";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import type { Document, DocumentStatus } from "../types/api-v1";
import { useDocumentPolling } from "./useDocumentPolling";

vi.mock("../api/documents", () => ({
  documentsApi: { getDocument: vi.fn() },
}));

function doc(status: DocumentStatus = "uploaded", version = 1): Document {
  return {
    ...(documentFixture as Document),
    status,
    version,
    error_code: status === "error" ? "txt_encoding" : null,
    error_message: status === "error" ? "Не удалось прочитать файл." : null,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;

  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });

  return { promise, resolve, reject };
}

function mount(documents: Document[] = [doc()], strict = false) {
  const session = new AbortController();
  const onDocument = vi.fn();
  const onUnavailable = vi.fn();

  const initialProps = {
    workspaceId: documentFixture.workspace_id as string | null,
    signal: session.signal,
    documents,
    onDocument,
    onUnavailable,
  };

  const hook = renderHook(
    (props: typeof initialProps) => {
      const polling = useDocumentPolling({
        workspaceId: props.workspaceId,
        sessionSignal: props.signal,
        onDocument: props.onDocument,
        onUnavailable: props.onUnavailable,
      });

      const { observe } = polling;

      useEffect(() => observe(props.documents), [observe, props.documents]);

      return polling;
    },
    { initialProps, ...(strict ? { wrapper: StrictMode } : {}) },
  );

  return { ...hook, session, onDocument, onUnavailable, initialProps };
}

async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.resetAllMocks();

  vi.mocked(documentsApi.getDocument).mockResolvedValue(doc("ready", 3));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("обновляет полный документ uploaded → processing → ready и прекращает polling", async () => {
  vi.mocked(documentsApi.getDocument)
    .mockResolvedValueOnce(doc("processing", 2))
    .mockResolvedValueOnce(doc("ready", 3));

  const { onDocument, result } = mount();

  await advance();

  expect(onDocument).toHaveBeenLastCalledWith(doc("processing", 2));
  expect(documentsApi.getDocument).toHaveBeenCalledWith(
    documentFixture.workspace_id,
    documentFixture.id,
    expect.any(AbortSignal),
  );

  await advance(2000);

  expect(onDocument).toHaveBeenLastCalledWith(doc("ready", 3));

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(2);
  expect(result.current.pollingErrors).toEqual({});
});

it.each(["ready", "error"] as const)(
  "не запускает polling уже завершённого документа %s",
  async (status) => {
    mount([doc(status, 3)]);

    await advance(10000);

    expect(documentsApi.getDocument).not.toHaveBeenCalled();
  },
);

it("передаёт серверную ошибку обработки как документ, а не как ошибку polling", async () => {
  vi.mocked(documentsApi.getDocument).mockResolvedValueOnce(doc("error", 3));

  const { result, onDocument } = mount();

  await advance();

  expect(onDocument).toHaveBeenCalledWith(
    expect.objectContaining({
      status: "error",
      error_code: "txt_encoding",
      error_message: "Не удалось прочитать файл.",
    }),
  );

  expect(result.current.pollingErrors).toEqual({});

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("не создаёт параллельные GET при повторном observe и медленном ответе", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { result } = mount();

  act(() => {
    result.current.observe([doc()]);
    result.current.observe([doc("processing", 2)]);
  });

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);

  await act(async () => pending.resolve(doc("processing", 2)));

  await advance(2000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(2);
});

it("сбой GET приостанавливает polling до ручного повтора, не меняя статус документа", async () => {
  vi.mocked(documentsApi.getDocument).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const original = doc();
  const { result, onDocument } = mount([original]);

  await advance();

  expect(result.current.pollingErrors[original.id]).toContain(
    "Не удалось связаться",
  );
  expect(original.status).toBe("uploaded");
  expect(onDocument).not.toHaveBeenCalled();

  await advance(10000);

  act(() => result.current.observe([doc("processing", 2)]));

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);

  act(() => {
    result.current.retry(original.id);
    result.current.retry(original.id);
  });

  await advance();

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(2);
  expect(result.current.pollingErrors).toEqual({});
  expect(onDocument).toHaveBeenCalledWith(doc("ready", 3));
});

it("404 инвалидирует документ один раз и не возвращает его по старым данным", async () => {
  vi.mocked(documentsApi.getDocument).mockRejectedValueOnce(
    new ApiRequestError(404, "document_not_found", "Документ недоступен.", {
      code: "document_not_found",
    }),
  );

  const { result, onUnavailable, onDocument } = mount();

  await advance();

  expect(onUnavailable).toHaveBeenCalledOnce();
  expect(onUnavailable).toHaveBeenCalledWith(documentFixture.id);

  act(() => {
    result.current.observe([doc()]);
    result.current.retry(documentFixture.id);
  });

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
  expect(onDocument).not.toHaveBeenCalled();
  expect(result.current.pollingErrors).toEqual({});
});

it("forget отменяет незавершённый запрос и блокирует его запоздавший ответ", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { result, onDocument } = mount();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  act(() => result.current.forget(documentFixture.id));

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(doc("ready", 3)));

  act(() => result.current.observe([doc()]));

  await advance(10000);

  expect(onDocument).not.toHaveBeenCalled();
  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("готовый документ из списка останавливает старый GET и не откатывается в processing", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { result, onDocument } = mount();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  act(() => result.current.observe([doc("ready", 3)]));

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(doc("processing", 2)));

  act(() => result.current.observe([doc()]));

  await advance(10000);

  expect(onDocument).not.toHaveBeenCalled();
  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("не передаёт в интерфейс устаревшую версию документа", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(doc("ready", 4));

  const { result, onDocument } = mount();

  act(() => result.current.observe([doc("processing", 3)]));

  await act(async () => pending.resolve(doc("processing", 2)));

  expect(onDocument).not.toHaveBeenCalled();

  await advance(2000);

  expect(onDocument).toHaveBeenCalledWith(doc("ready", 4));
});

it("новые callbacks не отменяют запрос; результат получает актуальный обработчик", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { rerender, initialProps, onDocument } = mount();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];
  const freshCallback = vi.fn();

  rerender({ ...initialProps, onDocument: freshCallback });

  expect(signal?.aborted).toBe(false);

  await act(async () => pending.resolve(doc("ready", 3)));

  expect(freshCallback).toHaveBeenCalledOnce();
  expect(onDocument).not.toHaveBeenCalled();
});

it("при смене пространства отменяет запрос и игнорирует ответ старого владельца", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { result, rerender, initialProps, onDocument } = mount();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  rerender({ ...initialProps, workspaceId: "another", documents: [] });

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(doc("ready", 3)));

  expect(onDocument).not.toHaveBeenCalled();
  expect(result.current.pollingErrors).toEqual({});
});

it("отмена сессии очищает ошибки и запрещает старый retry", async () => {
  vi.mocked(documentsApi.getDocument).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const { result, session } = mount();

  await advance();

  expect(result.current.pollingErrors[documentFixture.id]).toBeTruthy();

  act(() => session.abort());

  expect(result.current.pollingErrors).toEqual({});

  act(() => {
    result.current.retry(documentFixture.id);
    result.current.observe([doc()]);
  });

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("размонтирование убирает таймер и отменяет запросы", async () => {
  vi.mocked(documentsApi.getDocument).mockResolvedValueOnce(
    doc("processing", 2),
  );

  const { unmount } = mount();

  await advance();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  unmount();

  expect(signal?.aborted).toBe(true);
  expect(vi.getTimerCount()).toBe(0);

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("ошибка обработчика данных позволяет повторить GET без переобработки документа", async () => {
  const { result, onDocument } = mount();

  onDocument.mockImplementationOnce(() => {
    throw new Error("internal callback error");
  });

  await advance();

  expect(result.current.pollingErrors[documentFixture.id]).toContain(
    "данные документа",
  );

  act(() => result.current.retry(documentFixture.id));

  await advance();

  expect(onDocument).toHaveBeenCalledTimes(2);
  expect(result.current.pollingErrors).toEqual({});
});

it("ошибка очистки недоступного документа даёт контролируемое сообщение", async () => {
  vi.mocked(documentsApi.getDocument).mockRejectedValueOnce(
    new ApiRequestError(404, "document_not_found", "Документ недоступен."),
  );

  const { result, onUnavailable } = mount();

  onUnavailable.mockImplementationOnce(() => {
    throw new Error("internal callback error");
  });

  await advance();

  expect(result.current.syncError).toContain("Обновите страницу");
  expect(result.current.syncError).not.toContain("internal");
});

it("не опрашивает чужие документы и неопределённое пространство", async () => {
  const { result, rerender, initialProps } = mount([
    { ...doc(), workspace_id: "another" },
  ]);

  expect(documentsApi.getDocument).not.toHaveBeenCalled();

  rerender({ ...initialProps, workspaceId: null, documents: [doc()] });

  act(() => result.current.observe([doc()]));

  await advance(10000);

  expect(documentsApi.getDocument).not.toHaveBeenCalled();
});

it("StrictMode не принимает результат отменённого первого запуска", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(doc("ready", 3));

  const { onDocument } = mount([doc()], true);

  await advance();

  expect(vi.mocked(documentsApi.getDocument).mock.calls[0][2]?.aborted).toBe(
    true,
  );

  await act(async () => pending.resolve(doc("processing", 2)));

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(2);
  expect(onDocument).toHaveBeenCalledOnce();
  expect(onDocument).toHaveBeenCalledWith(doc("ready", 3));
});

it("свежий завершённый документ очищает ошибку polling без нового GET", async () => {
  const { result, onDocument } = mount();

  onDocument.mockImplementationOnce(() => {
    throw new Error("callback failed");
  });

  await advance();

  expect(result.current.pollingErrors[documentFixture.id]).toBeTruthy();

  act(() => result.current.observe([doc("ready", 3)]));

  expect(result.current.pollingErrors).toEqual({});

  await advance(10000);

  expect(documentsApi.getDocument).toHaveBeenCalledTimes(1);
});

it("ready PDF с queued reprocess опрашивается до завершения без потери готового статуса", async () => {
  const queued: Document = {
    ...doc("ready", 4),
    format: "pdf",
    operation: {
      kind: "reprocess",
      state: "queued",
      error_code: null,
      error_message: null,
    },
  };
  vi.mocked(documentsApi.getDocument)
    .mockResolvedValueOnce({
      ...queued,
      version: 5,
      operation: { ...queued.operation!, state: "running" },
    })
    .mockResolvedValueOnce({ ...queued, version: 6, operation: null });
  const { onDocument } = mount([queued]);
  await advance();
  expect(onDocument).toHaveBeenLastCalledWith(
    expect.objectContaining({
      status: "ready",
      operation: expect.objectContaining({ state: "running" }),
    }),
  );
  await advance(2000);
  expect(onDocument).toHaveBeenLastCalledWith(
    expect.objectContaining({ status: "ready", operation: null, version: 6 }),
  );
  await advance(10000);
  expect(documentsApi.getDocument).toHaveBeenCalledTimes(2);
});
