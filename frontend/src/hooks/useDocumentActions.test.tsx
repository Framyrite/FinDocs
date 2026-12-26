import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "../api/documents";
import { ApiRequestError } from "../api/errors";
import type { Workspace, Document } from "../types/api-v1";
import type { DownloadedFile } from "../api/download";
import { saveFile } from "../utils/save-file";
import { useDocumentActions } from "./useDocumentActions";

vi.mock("../api/documents", () => ({
  documentsApi: {
    uploadDocument: vi.fn(),
    deleteDocument: vi.fn(),
    getOriginal: vi.fn(),
  },
}));

vi.mock("../utils/save-file", () => ({
  saveFile: vi.fn(),
}));

const workspace = workspaceFixture as Workspace;
const document = documentFixture as Document;

const file = () => new File(["Текст"], "пример.txt", { type: "text/plain" });

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;

  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });

  return { promise, resolve, reject };
}

function mount(initial: Workspace | null = workspace) {
  const session = new AbortController();

  const callbacks = {
    onUploaded: vi.fn(),
    onUnavailable: vi.fn(),
    reloadDocuments: vi.fn(),
    refreshWorkspace: vi.fn().mockResolvedValue(undefined),
  };

  const hook = renderHook(
    (props: { workspace: Workspace | null; signal: AbortSignal }) =>
      useDocumentActions({
        ...callbacks,
        workspace: props.workspace,
        sessionSignal: props.signal,
      }),
    {
      initialProps: {
        workspace: initial,
        signal: session.signal,
      },
    },
  );

  return { ...hook, ...callbacks, session };
}

beforeEach(() => {
  vi.resetAllMocks();

  vi.mocked(documentsApi.uploadDocument).mockResolvedValue({
    ...document,
    status: "uploaded",
  });
  vi.mocked(documentsApi.deleteDocument).mockResolvedValue(undefined);
  vi.mocked(documentsApi.getOriginal).mockResolvedValue({
    blob: new Blob(["Текст"]),
    filename: document.filename,
  });
});

afterEach(cleanup);

it("передаёт принятый документ и обновляет список и квоты после загрузки", async () => {
  const { result, onUploaded, reloadDocuments, refreshWorkspace } = mount();

  await act(async () => result.current.upload(file()));

  expect(onUploaded).toHaveBeenCalledWith(
    expect.objectContaining({
      id: document.id,
      status: "uploaded",
    }),
  );
  expect(reloadDocuments).toHaveBeenCalledTimes(1);
  expect(refreshWorkspace).toHaveBeenCalledTimes(1);
  expect(result.current.uploading).toBe(false);
});

it("сбой последующего обновления не превращает принятый файл в неудачную загрузку", async () => {
  const { result, onUploaded, refreshWorkspace } = mount();

  onUploaded.mockImplementation(() => {
    throw new Error("internal callback failure");
  });
  refreshWorkspace.mockRejectedValueOnce(new Error("internal refresh failure"));

  await act(async () => {
    await expect(result.current.upload(file())).resolves.toBeUndefined();
  });

  expect(documentsApi.uploadDocument).toHaveBeenCalledTimes(1);

  await waitFor(() =>
    expect(result.current.syncError).toContain("Не удалось обновить"),
  );

  expect(result.current.syncError).not.toContain("internal");
});

it.each([
  new File(["Текст"], "table.xlsx"),
  new File([], "empty.txt"),
  new File([new Uint8Array(10 * 1024 * 1024 + 1)], "large.txt"),
])("не отправляет локально неподходящий файл: %s", async (invalid) => {
  const { result } = mount();

  await act(async () => {
    await expect(result.current.upload(invalid)).rejects.toBeInstanceOf(Error);
  });

  expect(documentsApi.uploadDocument).not.toHaveBeenCalled();
});

it("не отправляет файл при исчерпанной квоте", async () => {
  const full: Workspace = {
    ...workspace,
    usage: {
      ...workspace.usage,
      document_count: workspace.usage.document_limit,
    },
  };

  const { result } = mount(full);

  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow(
      "лимит документов",
    );
  });

  expect(documentsApi.uploadDocument).not.toHaveBeenCalled();
});

it("не отправляет файл, который не помещается в оставшуюся квоту места", async () => {
  const full: Workspace = {
    ...workspace,
    usage: {
      ...workspace.usage,
      storage_bytes: workspace.usage.storage_limit_bytes - 1,
    },
  };

  const { result } = mount(full);

  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow(
      "Недостаточно места",
    );
  });

  expect(documentsApi.uploadDocument).not.toHaveBeenCalled();
});

it("блокирует параллельную отправку и не повторяет POST автоматически", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.uploadDocument).mockReturnValueOnce(pending.promise);

  const { result } = mount();
  let request!: Promise<void>;

  act(() => {
    request = result.current.upload(file());
  });

  expect(result.current.uploading).toBe(true);

  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow("Дождитесь");
  });

  expect(documentsApi.uploadDocument).toHaveBeenCalledTimes(1);

  await act(async () => {
    pending.resolve(document);
    await request;
  });
});

it("ошибка квоты с сервера остаётся ошибкой файла, но обновляет данные библиотеки", async () => {
  vi.mocked(documentsApi.uploadDocument).mockRejectedValueOnce(
    new ApiRequestError(
      409,
      "document_limit_reached",
      "Лимит документов исчерпан.",
      { code: "document_limit_reached" },
    ),
  );

  const { result, onUploaded, refreshWorkspace } = mount();

  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow(
      "Лимит документов исчерпан.",
    );
  });

  expect(onUploaded).not.toHaveBeenCalled();
  expect(refreshWorkspace).toHaveBeenCalledTimes(1);
  expect(documentsApi.uploadDocument).toHaveBeenCalledTimes(1);
});

it("не удаляет документ без can_delete", async () => {
  const { result, onUnavailable } = mount();

  await act(async () => {
    expect(
      await result.current.remove({
        ...document,
        can_delete: false,
      }),
    ).toBe(false);
  });

  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();
  expect(onUnavailable).not.toHaveBeenCalled();
  expect(result.current.errors[document.id]).toContain("недоступно");
});

it("после DELETE 204 инвалидирует документ и обновляет данные", async () => {
  const { result, onUnavailable, reloadDocuments, refreshWorkspace } = mount();

  await act(async () => {
    expect(await result.current.remove(document)).toBe(true);
  });

  expect(onUnavailable).toHaveBeenCalledWith(document.id);
  expect(reloadDocuments).toHaveBeenCalledTimes(1);
  expect(refreshWorkspace).toHaveBeenCalledTimes(1);
});

it("при DELETE 404 не сообщает об успешном удалении, но очищает связанные данные", async () => {
  vi.mocked(documentsApi.deleteDocument).mockRejectedValueOnce(
    new ApiRequestError(404, "document_not_found", "Документ недоступен."),
  );

  const { result, onUnavailable, reloadDocuments } = mount();

  await act(async () => {
    expect(await result.current.remove(document)).toBe(false);
  });

  expect(onUnavailable).toHaveBeenCalledWith(document.id);
  expect(reloadDocuments).toHaveBeenCalledTimes(1);
  expect(result.current.notice).toContain("уже удалён");
});

it("ошибка удаления сохраняет документ и не изображает успех", async () => {
  vi.mocked(documentsApi.deleteDocument).mockRejectedValueOnce(
    new ApiRequestError(500, "internal_error", "Не удалось удалить документ."),
  );

  const { result, onUnavailable, reloadDocuments } = mount();

  await act(async () => {
    expect(await result.current.remove(document)).toBe(false);
  });

  expect(onUnavailable).not.toHaveBeenCalled();
  expect(reloadDocuments).not.toHaveBeenCalled();
  expect(result.current.errors[document.id]).toBe(
    "Не удалось удалить документ.",
  );
});

it("двойное подтверждение удаления не отправляет два DELETE", async () => {
  const pending = deferred<void>();

  vi.mocked(documentsApi.deleteDocument).mockReturnValueOnce(pending.promise);

  const { result } = mount();
  let request!: Promise<boolean>;

  act(() => {
    request = result.current.remove(document);
  });

  await act(async () => {
    expect(await result.current.remove(document)).toBe(false);
  });

  expect(documentsApi.deleteDocument).toHaveBeenCalledTimes(1);

  await act(async () => {
    pending.resolve();
    await request;
  });
});

it("сохраняет скачанный Blob и имя с проверкой отмены", async () => {
  const { result } = mount();

  await act(async () => {
    expect(await result.current.download(document)).toBe(true);
  });

  expect(saveFile).toHaveBeenCalledWith(
    expect.any(Blob),
    document.filename,
    expect.any(AbortSignal),
  );
});

it("удаление отменяет незавершённое скачивание этого документа", async () => {
  const pending = deferred<DownloadedFile>();

  vi.mocked(documentsApi.getOriginal).mockReturnValueOnce(pending.promise);

  const { result } = mount();
  let request!: Promise<boolean>;

  act(() => {
    request = result.current.download(document);
  });

  const signal = vi.mocked(documentsApi.getOriginal).mock.calls[0][2];

  await act(async () => result.current.remove(document));

  expect(signal?.aborted).toBe(true);

  await act(async () => {
    pending.resolve({
      blob: new Blob(["Текст"]),
      filename: document.filename,
    });
    expect(await request).toBe(false);
  });

  expect(saveFile).not.toHaveBeenCalled();
});

it("document_not_found при скачивании очищает связанные данные без запуска скачивания", async () => {
  vi.mocked(documentsApi.getOriginal).mockRejectedValueOnce(
    new ApiRequestError(404, "Документ недоступен.", undefined, {
      code: "document_not_found",
    }),
  );

  const { result, onUnavailable } = mount();

  await act(async () => {
    expect(await result.current.download(document)).toBe(false);
  });

  expect(onUnavailable).toHaveBeenCalledWith(document.id);
  expect(saveFile).not.toHaveBeenCalled();
});

it("при смене сессии отменяет загрузку и не передаёт старый документ новому владельцу", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.uploadDocument).mockReturnValueOnce(pending.promise);

  const { result, session, onUploaded } = mount();
  let request!: Promise<void>;

  act(() => {
    request = result.current.upload(file());
  });

  const rejected = expect(request).rejects.toMatchObject({
    name: "AbortError",
  });

  const signal = vi.mocked(documentsApi.uploadDocument).mock.calls[0][2];

  act(() => session.abort());

  expect(signal?.aborted).toBe(true);
  expect(result.current.uploading).toBe(false);

  await act(async () => {
    pending.resolve(document);
    await rejected;
  });

  expect(onUploaded).not.toHaveBeenCalled();
});

it("не принимает запоздавшее скачивание предыдущего пространства", async () => {
  const pending = deferred<DownloadedFile>();

  vi.mocked(documentsApi.getOriginal).mockReturnValueOnce(pending.promise);

  const { result, rerender, session } = mount();
  let request!: Promise<boolean>;

  act(() => {
    request = result.current.download(document);
  });

  const signal = vi.mocked(documentsApi.getOriginal).mock.calls[0][2];

  rerender({
    workspace: { ...workspace, id: "another" },
    signal: session.signal,
  });

  expect(signal?.aborted).toBe(true);

  await act(async () => {
    pending.resolve({
      blob: new Blob(["Текст"]),
      filename: document.filename,
    });
    await request;
  });

  expect(saveFile).not.toHaveBeenCalled();
  expect(result.current.downloadingIds).toEqual([]);
});

it("не выполняет действия с документом другого пространства", async () => {
  const { result } = mount();
  const foreign: Document = {
    ...document,
    workspace_id: "another",
  };

  await act(async () => {
    await result.current.remove(foreign);
    await result.current.download(foreign);
  });

  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();
  expect(documentsApi.getOriginal).not.toHaveBeenCalled();
});

it("после размонтирования отменяет запрос и игнорирует его результат", async () => {
  const pending = deferred<void>();

  vi.mocked(documentsApi.deleteDocument).mockReturnValueOnce(pending.promise);

  const { result, unmount, onUnavailable } = mount();
  let request!: Promise<boolean>;

  act(() => {
    request = result.current.remove(document);
  });

  const signal = vi.mocked(documentsApi.deleteDocument).mock.calls[0][2];

  unmount();

  expect(signal?.aborted).toBe(true);

  await act(async () => {
    pending.resolve();
    expect(await request).toBe(false);
  });

  expect(onUnavailable).not.toHaveBeenCalled();
});

it("обновление квот того же пространства не отменяет выполняющуюся загрузку", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.uploadDocument).mockReturnValueOnce(pending.promise);

  const { result, rerender, session, onUploaded } = mount();
  let request!: Promise<void>;

  act(() => {
    request = result.current.upload(file());
  });

  const signal = vi.mocked(documentsApi.uploadDocument).mock.calls[0][2];

  rerender({
    workspace: {
      ...workspace,
      usage: {
        ...workspace.usage,
        document_count: 2,
      },
    },
    signal: session.signal,
  });

  expect(signal?.aborted).toBe(false);

  await act(async () => {
    pending.resolve(document);
    await request;
  });

  expect(onUploaded).toHaveBeenCalledTimes(1);
});

it("в архивном пространстве разрешает чтение, но не отправляет загрузку и удаление", async () => {
  const { result } = mount({
    ...workspace,
    status: "archived",
  });

  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow("недоступна");
  });

  await act(async () => {
    expect(await result.current.remove(document)).toBe(false);
  });

  await act(async () => {
    expect(await result.current.download(document)).toBe(true);
  });

  expect(documentsApi.uploadDocument).not.toHaveBeenCalled();
  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();
  expect(saveFile).toHaveBeenCalledTimes(1);
});

it.each(["blob_not_found", undefined] as const)(
  "404 с кодом %s сохраняет документ и показывает ошибку скачивания",
  async (code) => {
    vi.mocked(documentsApi.getOriginal).mockRejectedValueOnce(
      new ApiRequestError(404, "Оригинал недоступен.", "Оригинал недоступен.", {
        code,
      }),
    );
    const { result, onUnavailable, reloadDocuments } = mount();

    await act(async () => {
      expect(await result.current.download(document)).toBe(false);
    });

    expect(onUnavailable).not.toHaveBeenCalled();
    expect(reloadDocuments).not.toHaveBeenCalled();
    expect(result.current.errors[document.id]).toBe("Оригинал недоступен.");
    expect(result.current.notice).toBeNull();
    expect(saveFile).not.toHaveBeenCalled();

    await act(async () => {
      expect(await result.current.download(document)).toBe(true);
    });
    expect(saveFile).toHaveBeenCalledTimes(1);
    expect(result.current.errors[document.id]).toBe("");
  },
);

it.each(["owner", "editor"] as const)(
  "Beta %s может загрузить TXT в общее пространство",
  async (my_role) => {
    const shared: Workspace = { ...workspace, kind: "shared", my_role };
    const { result } = mount(shared);
    await act(async () => result.current.upload(file()));
    expect(documentsApi.uploadDocument).toHaveBeenCalledOnce();
  },
);
it("Beta viewer может скачать оригинал, но не загрузить или удалить документ", async () => {
  const { result } = mount({ ...workspace, kind: "shared", my_role: "viewer" });
  await act(async () => {
    await expect(result.current.upload(file())).rejects.toThrow("Загрузка");
    expect(await result.current.remove({ ...document, can_delete: true })).toBe(
      false,
    );
    expect(await result.current.download(document)).toBe(true);
  });
  expect(documentsApi.uploadDocument).not.toHaveBeenCalled();
  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();
  expect(documentsApi.getOriginal).toHaveBeenCalledOnce();
});
it("Beta editor не удаляет чужой документ с can_delete=false", async () => {
  const { result } = mount({ ...workspace, kind: "shared", my_role: "editor" });
  await act(async () =>
    expect(
      await result.current.remove({ ...document, can_delete: false }),
    ).toBe(false),
  );
  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();
});
