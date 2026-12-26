import { useEffect, useEffectEvent, useState } from "react";
import { listPreviewBlocks } from "../../api/preview";
import type {
  PreviewInfo,
  PreviewBlock,
  PreviewBlockPage,
} from "../../api/preview";
import { ApiRequestError } from "../../api/errors";
import type { SourceDetail } from "../../types/api-v1";
import "./text-preview.css";

interface Props {
  workspaceId: string;
  info: PreviewInfo;
  source?: SourceDetail;
  signal: AbortSignal;
  onUnavailable: (error: unknown) => void;
}

type Query = { around_block?: string; page?: number; cursor?: string };

function highlight(block: PreviewBlock, source?: SourceDetail) {
  if (!source || !source.quote) return block.text;
  const start = Math.max(block.start_char, source.start_char);
  const end = Math.min(block.end_char, source.end_char);
  if (start >= end) return block.text;
  const chars = Array.from(block.text);
  const quote = Array.from(source.quote);
  const from = start - block.start_char;
  const to = end - block.start_char;
  const fragment = chars.slice(from, to).join("");
  if (
    to > chars.length ||
    fragment !==
      quote.slice(start - source.start_char, end - source.start_char).join("")
  )
    return block.text;
  return (
    <>
      {chars.slice(0, from).join("")}
      <mark>{fragment}</mark>
      {chars.slice(to).join("")}
    </>
  );
}

export function TextPreview(props: Props) {
  const { info, source } = props;
  const valid =
    source?.document_id === info.document_id && source.run_id === info.run_id
      ? source
      : undefined;
  return (
    <Reader
      key={JSON.stringify([
        props.workspaceId,
        info.document_id,
        info.run_id,
        valid?.id,
        valid?.block_id,
      ])}
      {...props}
      source={valid}
    />
  );
}
function Reader({
  workspaceId,
  info,
  source: validSource,
  signal,
  onUnavailable,
}: Props) {
  const [activeQuery, setQuery] = useState<Query>(() =>
    validSource ? { around_block: validSource.block_id } : {},
  );
  const [result, setResult] = useState<{
    query: Query;
    signal: AbortSignal;
    page: PreviewBlockPage | null;
  } | null>(null);
  const [expired, setExpired] = useState<AbortSignal | null>(null);
  const unavailable = useEffectEvent(onUnavailable);
  useEffect(() => {
    const controller = new AbortController();
    const abort = () => {
      controller.abort();
      setExpired(signal);
    };
    if (signal.aborted) return;
    signal.addEventListener("abort", abort, { once: true });
    async function load() {
      try {
        const page = await listPreviewBlocks(
          workspaceId,
          info.document_id,
          { run_id: info.run_id, ...activeQuery },
          controller.signal,
        );
        if (!controller.signal.aborted)
          setResult({ query: activeQuery, signal, page });
      } catch (error) {
        if (controller.signal.aborted) return;
        if (
          error instanceof ApiRequestError &&
          [401, 403, 404, 409, 410].includes(error.status)
        )
          unavailable(error);
        setResult({ query: activeQuery, signal, page: null });
      }
    }
    void load();
    return () => {
      signal.removeEventListener("abort", abort);
      controller.abort();
    };
  }, [workspaceId, info.document_id, info.run_id, signal, activeQuery]);
  if (signal.aborted || expired === signal) return null;
  const visible =
    result?.query === activeQuery && result.signal === signal
      ? result.page
      : undefined;
  const navigate = setQuery;
  return (
    <div className="text-preview">
      {info.outline.length > 0 && (
        <nav aria-label="Оглавление">
          <h3>Оглавление</h3>
          <ol>
            {info.outline.map((heading) => (
              <li key={heading.block_id}>
                <button
                  type="button"
                  onClick={() => navigate({ around_block: heading.block_id })}
                >
                  {heading.title}
                </button>
              </li>
            ))}
          </ol>
        </nav>
      )}
      <section aria-label="Текст документа" aria-busy={visible === undefined}>
        {info.format === "pdf" && info.page_count && (
          <div className="text-preview-navigation">
            <label>
              Страница{" "}
              <select
                value={activeQuery.page ?? ""}
                onChange={(event) =>
                  navigate(
                    event.target.value
                      ? { page: Number(event.target.value) }
                      : {},
                  )
                }
              >
                <option value="">Все страницы</option>
                {Array.from({ length: info.page_count }, (_, index) => (
                  <option key={index + 1} value={index + 1}>
                    {index + 1}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
        {visible === undefined ? (
          <p role="status">Загружаем текст…</p>
        ) : visible === null ? (
          <div role="alert">
            <p>Не удалось загрузить текст документа.</p>
            <button
              type="button"
              onClick={() => {
                navigate({ ...activeQuery });
              }}
            >
              Повторить
            </button>
          </div>
        ) : (
          <>
            {visible.items.length === 0 ? (
              <p>Текст не найден.</p>
            ) : (
              <div className="text-preview-blocks">
                {visible.items.map((block) => (
                  <p
                    key={block.block_id}
                    ref={(node) => {
                      if (node && activeQuery.around_block === block.block_id)
                        node.scrollIntoView?.({ block: "center" });
                    }}
                    data-block-id={block.block_id}
                    data-kind={block.block_type}
                    role={
                      block.block_type === "heading" ? "heading" : undefined
                    }
                    aria-level={block.block_type === "heading" ? 3 : undefined}
                  >
                    {highlight(block, validSource)}
                  </p>
                ))}
              </div>
            )}
            <div className="text-preview-navigation">
              <button type="button" onClick={() => navigate({})}>
                В начало
              </button>
              {visible.next_cursor && (
                <button
                  type="button"
                  onClick={() =>
                    navigate({
                      ...(activeQuery.page ? { page: activeQuery.page } : {}),
                      cursor: visible.next_cursor!,
                    })
                  }
                >
                  Следующие блоки
                </button>
              )}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
