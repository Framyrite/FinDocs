import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { expect, vi, it } from "vitest";
import type { PreviewInfo } from "../../api/preview";
import type { SourceDetail } from "../../types/api-v1";
import { openPdf } from "./openPdf";
import { PdfPreview } from "./PdfPreview";
vi.mock("./openPdf", () => ({ openPdf: vi.fn() }));
vi.mock("pdfjs-dist", () => ({
  TextLayer: class {
    constructor(options: {
      container: HTMLElement;
      textContentSource: string[];
    }) {
      for (const text of options.textContentSource) {
        const line = document.createElement("span");
        line.textContent = text;
        options.container.append(line, document.createElement("br"));
      }
    }
    async render() {}
    cancel() {}
  },
}));
const info: PreviewInfo = {
  document_id: "doc",
  run_id: "run",
  format: "pdf",
  modes: ["text", "pdf_original"],
  block_count: 2,
  page_count: 3,
  outline: [],
  run_status: "active",
};
const source: SourceDetail = {
  id: "source",
  document_id: "doc",
  run_id: "run",
  filename: "f.pdf",
  format: "pdf",
  location: { kind: "pdf", page: 2, table: null },
  start_char: 0,
  end_char: 9,
  quote: "100 тысяч",
  block_id: "b",
  chunk_id: "c",
  location_label: "стр. 2",
  availability: "available",
  context: null,
};
function mount(text = ["Всего 100", "   тысяч рублей"]) {
  const page = {
    getViewport: ({ scale }: { scale: number }) => ({
      width: 20000 * scale,
      height: 20000 * scale,
      scale,
    }),
    render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
    cleanup: vi.fn(),
    streamTextContent: () => text,
    getAnnotations: async () =>
      [
        "https://example.org/a",
        "javascript:alert(1)",
        "file:///tmp/x",
        "mailto:user@example.org",
      ].map((url) => ({ subtype: "Link", url })),
  };
  const getPage = vi.fn().mockResolvedValue(page);
  vi.mocked(openPdf).mockResolvedValueOnce({
    numPages: 3,
    getPage,
  } as unknown as Awaited<ReturnType<typeof openPdf>>);
  const ctrl = new AbortController();
  const { container } = render(
    <PdfPreview
      workspaceId="ws"
      info={info}
      source={source}
      signal={ctrl.signal}
      onUnavailable={vi.fn()}
    />,
  );
  return { container, getPage, ctrl };
}
it("открывает физическую страницу и выделяет только совпавшую часть строки", async () => {
  const { container, getPage, ctrl } = mount();
  await waitFor(() =>
    expect(container.querySelectorAll("mark")).toHaveLength(2),
  );
  expect(getPage).toHaveBeenCalledWith(2);
  expect(container.querySelector("canvas")!.width).toBeLessThanOrEqual(2000);
  expect(container.querySelector("mark")).toHaveTextContent(/^100$/);
  fireEvent.click(screen.getByText("Далее"));
  await waitFor(() => expect(getPage).toHaveBeenCalledWith(3));
  expect(container.querySelector("mark")).toBeNull();
  expect(container.querySelectorAll("canvas")).toHaveLength(1);
  act(() => ctrl.abort());
  expect(container.textContent).toBe("");
  expect(vi.mocked(openPdf).mock.lastCall?.[2].aborted).toBe(true);
});
it.each(["100 тысяч и 100 тысяч", "200 тысяч"])(
  "оставляет страницу без неточной подсветки: %s",
  async (text) => {
    const { container } = mount([text]);
    await screen.findByText(/Не удалось точно/);
    expect(container.querySelector("mark")).toBeNull();
    expect(container.querySelector("canvas")).toBeTruthy();
  },
);
it("оставляет только http(s) и требует подтверждения перехода", async () => {
  const { container } = mount();
  fireEvent.click(await screen.findByText("Внешние ссылки (1)"));
  expect(container.querySelector("a")).toBeNull();
  fireEvent.click(screen.getByText("https://example.org/a"));
  const link = screen.getByRole("link");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
  expect(link).toHaveAttribute("href", "https://example.org/a");
  fireEvent.click(screen.getByText("Отмена"));
  expect(container.querySelector("a")).toBeNull();
});
