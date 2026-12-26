import { render, screen, fireEvent, act } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { TextPreview } from "./TextPreview";
import { listPreviewBlocks, type PreviewInfo } from "../../api/preview";
import type { SourceDetail } from "../../types/api-v1";
import { ApiRequestError } from "../../api/errors";
vi.mock("../../api/preview", () => ({ listPreviewBlocks: vi.fn() }));
const info: PreviewInfo = {
  document_id: "doc",
  run_id: "run",
  format: "txt",
  modes: ["text"],
  page_count: null,
  block_count: 2,
  run_status: "superseded",
  outline: [],
};
const location = { kind: "txt", start_char: 0, end_char: 4 } as const;
const source: SourceDetail = {
  id: "source",
  document_id: "doc",
  format: "txt",
  filename: "f.txt",
  run_id: "run",
  block_id: "b",
  chunk_id: "c",
  start_char: 1,
  end_char: 3,
  quote: "е́",
  location,
  location_label: "текст",
  availability: "reprocessed",
  context: null,
};
const block = {
  block_id: "b",
  position: 0,
  block_type: "text",
  text: "😀е́!",
  start_char: 0,
  end_char: 4,
  location,
} as const;
const page = { run_id: "run", items: [block], next_cursor: null };
function mount() {
  const ctrl = new AbortController();
  const onUnavailable = vi.fn();
  const { container } = render(
    <TextPreview
      workspaceId="ws"
      info={info}
      source={source}
      signal={ctrl.signal}
      onUnavailable={onUnavailable}
    />,
  );
  return { container, ctrl, onUnavailable };
}
it("открывает исходный блок и выделяет кодовые точки после эмодзи", async () => {
  vi.mocked(listPreviewBlocks).mockResolvedValueOnce(page);
  const { container, ctrl } = mount();
  expect((await screen.findByText(source.quote)).tagName).toBe("MARK");
  expect(listPreviewBlocks).toHaveBeenLastCalledWith(
    "ws",
    "doc",
    { run_id: "run", around_block: "b" },
    expect.any(AbortSignal),
  );
  act(() => ctrl.abort());
  expect(container.textContent).toBe("");
});
it("не выполняет HTML и не выделяет несовпадающий текст", async () => {
  vi.mocked(listPreviewBlocks).mockResolvedValueOnce({
    ...page,
    items: [{ ...block, text: "<script>alert(1)</script>", end_char: 25 }],
  });
  const { container } = mount();
  await screen.findByText("<script>alert(1)</script>");
  expect(container.querySelector("script,mark")).toBeNull();
});
it("переходит по курсору и сообщает об истечении версии", async () => {
  vi.mocked(listPreviewBlocks)
    .mockResolvedValueOnce({ ...page, next_cursor: "cursor" })
    .mockRejectedValueOnce(
      new ApiRequestError(404, "expired", undefined, {
        code: "preview_run_expired",
      }),
    );
  const { onUnavailable } = mount();
  fireEvent.click(await screen.findByText("Следующие блоки"));
  await screen.findByRole("alert");
  expect(onUnavailable).toHaveBeenCalledWith(
    expect.objectContaining({ code: "preview_run_expired" }),
  );
  expect(listPreviewBlocks).toHaveBeenLastCalledWith(
    "ws",
    "doc",
    { run_id: "run", cursor: "cursor" },
    expect.any(AbortSignal),
  );
});
