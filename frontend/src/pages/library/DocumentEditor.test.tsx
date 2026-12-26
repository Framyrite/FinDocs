import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import fixture from "../../../../qa/contracts/fixtures/document.json";
import { DocumentEditor, ReprocessButton } from "./DocumentEditor";
import { documentsApi } from "../../api/documents";
import { foldersApi } from "../../api/folders";
import { ApiRequestError } from "../../api/errors";
import type { Document } from "../../types/api-v1";
vi.mock("../../api/documents", () => ({
  documentsApi: {
    updateDocument: vi.fn(),
    getDocument: vi.fn(),
    reprocessDocument: vi.fn(),
  },
}));
vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
const document = fixture as Document;
const changed = vi.fn(),
  close = vi.fn();
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
  vi.mocked(documentsApi.getDocument).mockResolvedValue(document);
  vi.mocked(documentsApi.updateDocument).mockResolvedValue(document);
});
afterEach(cleanup);
function mount() {
  const controller = new AbortController();
  const view = render(
    <DocumentEditor
      document={document}
      signal={controller.signal}
      onUpdated={changed}
      onClose={close}
    />,
  );
  return { ...view, user: userEvent.setup() };
}
it("после конфликта отправляет новую версию только по повторному подтверждению", async () => {
  vi.mocked(documentsApi.updateDocument)
    .mockRejectedValueOnce(
      new ApiRequestError(409, "conflict", undefined, {
        code: "version_conflict",
      }),
    )
    .mockResolvedValueOnce({ ...document, version: 9 });
  vi.mocked(documentsApi.getDocument).mockResolvedValue({
    ...document,
    version: 8,
  });
  const { user } = mount();
  const input = screen.getByLabelText("Имя документа");
  await user.clear(input);
  await user.type(input, "Материал.pdf");
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Сохранить" })).toBeEnabled(),
  );
  await user.click(screen.getByRole("button", { name: "Сохранить" }));
  await screen.findByText(/Данные изменились/);
  expect(documentsApi.updateDocument).toHaveBeenCalledTimes(1);
  expect(input).toHaveValue("Материал.pdf");
  await user.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() =>
    expect(documentsApi.updateDocument).toHaveBeenCalledTimes(2),
  );
  expect(vi.mocked(documentsApi.updateDocument).mock.calls[1][2]).toEqual({
    version: 8,
    filename: "Материал.pdf",
  });
});
it("размонтирование отменяет изменение и игнорирует поздний ответ", async () => {
  let resolve!: (document: Document) => void;
  vi.mocked(documentsApi.updateDocument).mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const { user, unmount } = mount();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Сохранить" })).toBeEnabled(),
  );
  await user.clear(screen.getByLabelText("Имя документа"));
  await user.type(screen.getByLabelText("Имя документа"), "Новое имя.pdf");
  await user.click(screen.getByRole("button", { name: "Сохранить" }));
  const signal = vi.mocked(documentsApi.updateDocument).mock.calls[0][3];
  unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => resolve(document));
  expect(changed).not.toHaveBeenCalled();
  expect(close).not.toHaveBeenCalled();
});
it("двойной клик по переобработке отправляет один POST", async () => {
  vi.mocked(documentsApi.reprocessDocument).mockReturnValueOnce(
    new Promise(() => {}),
  );
  render(
    <ReprocessButton
      document={document}
      signal={new AbortController().signal}
      onUpdated={changed}
    />,
  );
  await userEvent.dblClick(
    screen.getByRole("button", { name: "Повторить обработку" }),
  );
  expect(documentsApi.reprocessDocument).toHaveBeenCalledTimes(1);
});
