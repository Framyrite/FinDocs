import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { saveFile } from "./save-file";

const createUrl = vi.fn();
const revokeUrl = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();

  createUrl.mockReset().mockReturnValue("blob:findocs-test");
  revokeUrl.mockReset();

  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = createUrl;
      static revokeObjectURL = revokeUrl;
    },
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("запускает скачивание с именем файла и освобождает временный URL", () => {
  const clicked = vi.fn<(link: HTMLAnchorElement) => void>();

  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicked(this);
  });

  const blob = new Blob(["Текст"], {
    type: "application/octet-stream",
  });

  saveFile(blob, "пример.txt");

  const link = clicked.mock.calls[0][0];

  expect(createUrl).toHaveBeenCalledWith(blob);
  expect(link.download).toBe("пример.txt");
  expect(link.href).toBe("blob:findocs-test");
  expect(link.target).toBe("");
  expect(document.body.contains(link)).toBe(false);
  expect(revokeUrl).not.toHaveBeenCalled();

  vi.runAllTimers();

  expect(revokeUrl).toHaveBeenCalledWith("blob:findocs-test");
});

it("освобождает URL и удаляет ссылку, даже если скачивание не удалось запустить", () => {
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {
    throw new Error("download failed");
  });

  expect(() => saveFile(new Blob(["Текст"]), "пример.txt")).toThrow(
    "download failed",
  );

  expect(document.querySelector('a[download="пример.txt"]')).toBeNull();

  vi.runAllTimers();

  expect(revokeUrl).toHaveBeenCalledWith("blob:findocs-test");
});

it("не запускает скачивание после отмены запроса или смены пользователя", () => {
  const controller = new AbortController();
  controller.abort();

  expect(() =>
    saveFile(new Blob(["Текст"]), "пример.txt", controller.signal),
  ).toThrow();

  expect(createUrl).not.toHaveBeenCalled();
});
