import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  TextLayer,
  type PDFDocumentProxy,
  type PDFPageProxy,
  type RenderTask,
} from "pdfjs-dist";
import type { PreviewInfo } from "../../api/preview";
import type { SourceDetail } from "../../types/api-v1";
import { openPdf } from "./openPdf";
import "./pdf-preview.css";

interface Props {
  workspaceId: string;
  info: PreviewInfo;
  source?: SourceDetail;
  signal: AbortSignal;
  onUnavailable: (error: unknown) => void;
}

// Сопоставляем нормализованные пробелы с исходными UTF-16 индексами DOM.
// При неоднозначном совпадении безопаснее оставить только цитату в панели.
function highlight(container: HTMLElement, quote: string) {
  const query = quote.trim().replace(/\s+/gu, " ");
  if (!query) return false;
  const parts: { node: HTMLElement; start: number }[] = [];
  let raw = "";
  for (const node of container.children) {
    if (node instanceof HTMLBRElement) raw += "\n";
    else if (node instanceof HTMLElement) {
      parts.push({ node, start: raw.length });
      raw += node.textContent ?? "";
    }
  }
  const normalized = raw.replace(/\s+/gu, " ");
  const index = normalized.indexOf(query);
  if (index < 0 || normalized.indexOf(query, index + 1) >= 0) return false;
  let start = index,
    end = index + query.length;
  for (const match of raw.matchAll(/\s+/gu)) {
    if (match.index >= end) break;
    const extra = match[0].length - 1;
    if (match.index < start) start += extra;
    end += extra;
  }
  for (const { node, start: offset } of parts) {
    const text = node.textContent ?? "";
    const from = Math.max(0, start - offset),
      to = Math.min(text.length, end - offset);
    if (from >= to) continue;
    const mark = document.createElement("mark");
    mark.textContent = text.slice(from, to);
    node.replaceChildren(text.slice(0, from), mark, text.slice(to));
  }
  return true;
}

function externalLinks(annotations: unknown[]): string[] {
  const urls = new Set<string>();
  for (const annotation of annotations) {
    if (
      !annotation ||
      typeof annotation !== "object" ||
      !("subtype" in annotation) ||
      annotation.subtype !== "Link" ||
      !("url" in annotation) ||
      typeof annotation.url !== "string"
    )
      continue;
    const url = URL.parse(annotation.url);
    if (
      url &&
      ["https:", "http:"].includes(url.protocol) &&
      !url.username &&
      !url.password
    )
      urls.add(url.href);
  }
  return Array.from(urls);
}

function Sheet({
  pdf,
  number,
  quote,
  signal,
  onUnavailable,
}: {
  pdf: PDFDocumentProxy;
  number: number;
  quote?: string;
  signal: AbortSignal;
  onUnavailable: Props["onUnavailable"];
}) {
  const surface = useRef<HTMLDivElement>(null);
  const [links, setLinks] = useState<string[]>([]);
  const [confirm, setConfirm] = useState("");
  const [state, setState] = useState<"loading" | "ready" | "missing">(
    "loading",
  );
  const fail = useEffectEvent(onUnavailable);
  useEffect(() => {
    const host = surface.current;
    if (!host || signal.aborted) return;
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-label", "Страница " + number);
    let disposed = false;
    let task: RenderTask | undefined;
    let layer: TextLayer | undefined;
    let page: PDFPageProxy | undefined;
    async function draw(target: HTMLDivElement) {
      const loaded = await pdf.getPage(number);
      if (disposed) return;
      page = loaded;
      const natural = page.getViewport({ scale: 1 });
      const { width, height } = natural;
      if (!Number.isFinite(width + height) || Math.min(width, height) <= 0)
        throw new Error("Invalid PDF dimensions");
      const scale = Math.min(
        Math.max(240, target.parentElement?.clientWidth ?? target.clientWidth) /
          width,
        2,
        4096 / Math.max(width, height),
        Math.sqrt(4_000_000 / (width * height)),
      );
      const viewport = page.getViewport({ scale });
      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      target.replaceChildren(canvas);
      // Рисуем только статическое представление. Не подключаем формы,
      // обработчики аннотаций, переходы по ссылкам или сценарии PDF.
      task = page.render({ canvas, viewport });
      await task.promise;
      if (disposed) return;
      void loaded
        .getAnnotations()
        .then((annotations) => {
          if (!disposed) setLinks(externalLinks(annotations));
        })
        .catch(() => {
          /* Повреждённые аннотации не мешают чтению страницы. */
        });
      if (!quote) {
        setState("ready");
        return;
      }
      const overlay = document.createElement("div");
      overlay.className = "pdf-preview-layer";
      overlay.style.setProperty("--total-scale-factor", String(viewport.scale));
      target.append(overlay);
      try {
        layer = new TextLayer({
          container: overlay,
          viewport,
          textContentSource: page.streamTextContent(),
        });
        await layer.render();
        if (disposed) return;
        const found = highlight(overlay, quote);
        setState(found ? "ready" : "missing");
        overlay.querySelector("mark")?.scrollIntoView?.({ block: "center" });
      } catch {
        overlay.remove();
        if (!disposed) setState("missing");
      }
    }
    function dispose() {
      if (disposed) return;
      disposed = true;
      task?.cancel();
      layer?.cancel();
      canvas.width = canvas.height = 0;
      host?.replaceChildren();
      page?.cleanup();
    }
    signal.addEventListener("abort", dispose, { once: true });
    void draw(host).catch((error) => {
      if (!disposed) fail(error);
    });
    return () => {
      signal.removeEventListener("abort", dispose);
      dispose();
    };
  }, [pdf, number, quote, signal]);
  return (
    <>
      {state === "loading" && <p role="status">Открываем страницу…</p>}
      {state === "missing" && (
        <p role="status">
          Не удалось точно выделить цитату на странице. См. текст источника.
        </p>
      )}
      {links.length > 0 && (
        <details className="pdf-preview-links">
          <summary>Внешние ссылки ({links.length})</summary>
          {links.map((link) => (
            <div key={link}>
              <button type="button" onClick={() => setConfirm(link)}>
                {link}
              </button>
              {confirm === link && (
                <p>
                  Перейти на внешний сайт {new URL(link).origin}?{" "}
                  <a
                    href={link}
                    rel="noopener noreferrer"
                    target="_blank"
                    onClick={() => setConfirm("")}
                  >
                    Подтвердить переход
                  </a>{" "}
                  <button type="button" onClick={() => setConfirm("")}>
                    Отмена
                  </button>
                </p>
              )}
            </div>
          ))}
        </details>
      )}
      <div className="pdf-preview-scroll">
        <div className="pdf-preview-sheet" ref={surface} />
      </div>
    </>
  );
}

export function PdfPreview(props: Props) {
  const { source, workspaceId, info } = props;
  return (
    <Reader
      key={JSON.stringify([
        workspaceId,
        info.document_id,
        info.run_id,
        source?.id,
      ])}
      {...props}
    />
  );
}
function Reader({ workspaceId, info, source, signal, onUnavailable }: Props) {
  const target =
    source?.document_id === info.document_id &&
    source.run_id === info.run_id &&
    source.location.kind === "pdf"
      ? source.location.page
      : undefined;
  const [number, setNumber] = useState(target ?? 1);
  const [loaded, setLoaded] = useState<{
    pdf: PDFDocumentProxy;
    owner: AbortSignal;
    signal: AbortSignal;
  } | null>(null);
  const fail = useEffectEvent(onUnavailable);
  useEffect(() => {
    if (signal.aborted) return;
    const controller = new AbortController();
    const abort = () => {
      controller.abort();
      setLoaded(null);
    };
    signal.addEventListener("abort", abort, { once: true });
    const unavailable = (error: unknown) => {
      if (controller.signal.aborted) return;
      abort();
      fail(error);
    };
    void openPdf(workspaceId, info.document_id, controller.signal, unavailable)
      .then((pdf) => {
        if (controller.signal.aborted) return;
        if (target !== undefined && (target < 1 || target > pdf.numPages))
          throw new Error("Invalid PDF page");
        setLoaded({ pdf, owner: signal, signal: controller.signal });
      })
      .catch(unavailable);
    return () => {
      signal.removeEventListener("abort", abort);
      controller.abort();
    };
  }, [workspaceId, info.document_id, target, signal]);
  if (signal.aborted) return null;
  if (!loaded || loaded.owner !== signal)
    return <p role="status">Открываем PDF…</p>;
  const total = loaded.pdf.numPages;
  return (
    <section className="pdf-preview" aria-label="Оригинал PDF">
      <nav aria-label="Страницы PDF">
        <button
          type="button"
          disabled={number <= 1}
          onClick={() => setNumber(number - 1)}
        >
          Назад
        </button>
        <form
          key={number}
          onSubmit={(event) => {
            event.preventDefault();
            const page = Number(new FormData(event.currentTarget).get("page"));
            if (Number.isInteger(page) && page >= 1 && page <= total)
              setNumber(page);
          }}
        >
          <label>
            Страница{" "}
            <input
              type="number"
              name="page"
              defaultValue={number}
              min={1}
              max={total}
              required
            />
          </label>{" "}
          из {total}
          <button>Перейти</button>
        </form>
        <button
          type="button"
          disabled={number >= total}
          onClick={() => setNumber(number + 1)}
        >
          Далее
        </button>
      </nav>
      <Sheet
        key={number}
        number={number}
        pdf={loaded.pdf}
        quote={number === target ? source?.quote : undefined}
        signal={loaded.signal}
        onUnavailable={onUnavailable}
      />
    </section>
  );
}
