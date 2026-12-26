import { render, screen, fireEvent, act } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { DocumentPreview } from "./DocumentPreview";
import { getPreview, type PreviewInfo } from "../../api/preview";
import { ApiRequestError } from "../../api/errors";
import type { SourceDetail } from "../../types/api-v1";
vi.mock("../../api/preview", () => ({ getPreview: vi.fn() }));
vi.mock("./TextPreview", () => ({
  TextPreview: () => <p>Текст старой версии</p>,
}));
vi.mock("./PdfPreview", () => ({ PdfPreview: () => <p>Оригинал</p> }));
const info: PreviewInfo = {
  document_id: "doc",
  run_id: "old",
  format: "pdf",
  run_status: "superseded",
  modes: ["text", "pdf_original"],
  block_count: 3,
  page_count: 1,
  outline: [],
};
const source: SourceDetail = {
  id: "src",
  document_id: "doc",
  format: "pdf",
  run_id: "old",
  block_id: "b",
  chunk_id: "c",
  filename: "d.pdf",
  quote: "Цитата",
  start_char: 0,
  end_char: 6,
  location: { kind: "pdf", page: 1, table: null },
  location_label: "стр. 1",
  availability: "reprocessed",
  context: null,
};
function mount() {
  const ctrl = new AbortController(),
    onClose = vi.fn(),
    onUnavailable = vi.fn();
  render(
    <DocumentPreview
      workspaceId="ws"
      documentId="doc"
      filename="d.pdf"
      source={source}
      signal={ctrl.signal}
      onClose={onClose}
      onUnavailable={onUnavailable}
    />,
  );
  return { ctrl, onClose, onUnavailable };
}
it("открывает старый текст и переключается на новый PDF только по кнопке", async () => {
  vi.mocked(getPreview)
    .mockResolvedValueOnce(info)
    .mockResolvedValueOnce({ ...info, run_id: "new", run_status: "active" });
  const { ctrl, onClose } = mount();
  await screen.findByText("Текст старой версии");
  expect(getPreview).toHaveBeenLastCalledWith(
    "ws",
    "doc",
    "old",
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByText("Открыть актуальную версию"));
  await screen.findByText("Оригинал");
  expect(screen.queryByText("Цитата")).toBeNull();
  expect(getPreview).toHaveBeenLastCalledWith(
    "ws",
    "doc",
    undefined,
    expect.any(AbortSignal),
  );
  act(() => ctrl.abort());
  expect(onClose).toHaveBeenCalled();
});
it("оставляет цитату при истечении версии", async () => {
  vi.mocked(getPreview).mockRejectedValueOnce(
    new ApiRequestError(404, "expired", undefined, {
      code: "preview_run_expired",
    }),
  );
  const { onUnavailable } = mount();
  await screen.findByText("Цитата");
  expect(onUnavailable).not.toHaveBeenCalled();
  expect(screen.queryByText("Оригинал")).toBeNull();
});
it.each([403, 404, 409, 410])("скрывает данные при HTTP %i", async (status) => {
  vi.mocked(getPreview).mockRejectedValueOnce(
    new ApiRequestError(status, "error"),
  );
  const { onUnavailable } = mount();
  await screen.findByRole("alert");
  expect(onUnavailable).toHaveBeenCalled();
  expect(screen.queryByText("Цитата")).toBeNull();
});
