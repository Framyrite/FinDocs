import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import { openPdf } from "./openPdf";
vi.mock("pdfjs-dist/build/pdf.worker.mjs?url", () => ({
  default: "/assets/pdf.worker.mjs",
}));

vi.mock("../../api/config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const mock = vi.hoisted(() => ({
  get: vi.fn(),
  receive: vi.fn(),
  destroy: vi.fn(),
}));
vi.mock("pdfjs-dist", () => ({
  getDocument: mock.get,
  GlobalWorkerOptions: {},
  PDFDataRangeTransport: class {
    onDataRange = mock.receive;
  },
}));
const fetchMock = vi.fn<typeof fetch>();
const pdf = { numPages: 1 };
const controller = () => new AbortController();
const chunk = 256 * 1024;
function partial(bytes: number, range: string, status = 206) {
  return new Response(new Uint8Array(bytes), {
    status,
    headers: {
      "Content-Range": range,
      "Content-Type": "application/octet-stream",
    },
  });
}
beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  mock.destroy.mockResolvedValue(undefined);
  mock.get.mockReturnValue({
    promise: Promise.resolve(pdf),
    destroy: mock.destroy,
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("запрашивает только диапазоны оригинала и освобождает документ при отмене", async () => {
  const ctrl = controller();
  const unavailable = vi.fn();
  fetchMock
    .mockResolvedValueOnce(partial(chunk, `bytes 0-${chunk - 1}/${chunk + 2}`))
    .mockResolvedValueOnce(
      partial(2, `bytes ${chunk}-${chunk + 1}/${chunk + 2}`),
    );
  await expect(openPdf("w/a", "d?", ctrl.signal, unavailable)).resolves.toBe(
    pdf,
  );
  const [url, init] = fetchMock.mock.calls[0];
  expect(url).toBe("/api/v1/workspaces/w%2Fa/documents/d%3F/original");
  expect(init).toMatchObject({
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
  });
  expect(new Headers(init?.headers).get("Range")).toBe(`bytes=0-${chunk - 1}`);
  expect(GlobalWorkerOptions.workerSrc).toContain("pdf.worker");
  expect(getDocument).toHaveBeenCalledWith(
    expect.objectContaining({
      disableStream: true,
      disableAutoFetch: true,
      isEvalSupported: false,
      enableXfa: false,
    }),
  );
  const transport = mock.get.mock.calls[0][0].range;
  transport.requestDataRange(chunk, chunk + 2);
  await vi.waitFor(() =>
    expect(mock.receive).toHaveBeenCalledWith(chunk, new Uint8Array(2)),
  );
  expect(new Headers(fetchMock.mock.calls[1][1]?.headers).get("Range")).toBe(
    `bytes=${chunk}-${chunk + 1}`,
  );
  ctrl.abort();
  expect(mock.destroy).toHaveBeenCalledOnce();
  expect(unavailable).not.toHaveBeenCalled();
});
it.each([
  [200, 3, "bytes 0-2/3"],
  [206, 3, "bytes 1-3/4"],
  [206, 2, "bytes 0-2/3"],
  [206, 3, "bytes 0-2/*"],
] as const)(
  "отклоняет ответ %s с неверным диапазоном или длиной",
  async (status, count, range) => {
    fetchMock.mockResolvedValueOnce(partial(count, range, status));
    await expect(
      openPdf("ws", "doc", controller().signal, vi.fn()),
    ).rejects.toMatchObject({ status });
    expect(getDocument).not.toHaveBeenCalled();
  },
);
it("сообщает об утрате доступа после открытия и отменяет оставшиеся запросы", async () => {
  const ctrl = controller();
  const unavailable = vi.fn();
  fetchMock
    .mockResolvedValueOnce(partial(chunk, `bytes 0-${chunk - 1}/${chunk + 2}`))
    .mockResolvedValueOnce(
      Response.json(
        { error: { code: "document_not_found", message: "Недоступен" } },
        { status: 404 },
      ),
    );
  await openPdf("ws", "doc", ctrl.signal, unavailable);
  mock.get.mock.calls[0][0].range.requestDataRange(chunk, chunk + 2);
  await vi.waitFor(() =>
    expect(unavailable).toHaveBeenCalledWith(
      expect.objectContaining({ code: "document_not_found" }),
    ),
  );
  expect(fetchMock.mock.calls[1][1]?.signal?.aborted).toBe(true);
  ctrl.abort();
  expect(mock.destroy).toHaveBeenCalledOnce();
  expect(mock.receive).not.toHaveBeenCalled();
});
it("при уходе до готовности прерывает открытие", async () => {
  const ctrl = controller();
  fetchMock.mockResolvedValueOnce(partial(4, "bytes 0-3/4"));
  mock.get.mockReturnValueOnce({
    promise: new Promise(() => {}),
    destroy: mock.destroy,
  });
  const pending = openPdf("ws", "doc", ctrl.signal, vi.fn());
  await vi.waitFor(() => expect(getDocument).toHaveBeenCalledOnce());
  ctrl.abort();
  await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  expect(mock.destroy).toHaveBeenCalledOnce();
});
it("пока PDF открывается, ошибка следующего диапазона завершает ожидание", async () => {
  const ctrl = controller();
  const unavailable = vi.fn();
  fetchMock
    .mockResolvedValueOnce(partial(chunk, `bytes 0-${chunk - 1}/${chunk + 2}`))
    .mockResolvedValueOnce(
      partial(2, `bytes ${chunk}-${chunk + 1}/${chunk + 3}`),
    );
  mock.get.mockReturnValueOnce({
    promise: new Promise(() => {}),
    destroy: mock.destroy,
  });
  const pending = openPdf("ws", "doc", ctrl.signal, unavailable);
  await vi.waitFor(() => expect(getDocument).toHaveBeenCalledOnce());
  mock.get.mock.calls[0][0].range.requestDataRange(chunk, chunk + 2);
  await expect(pending).rejects.toMatchObject({ name: "ApiResponseError" });
  expect(mock.destroy).toHaveBeenCalledOnce();
  expect(unavailable).not.toHaveBeenCalled();
});
