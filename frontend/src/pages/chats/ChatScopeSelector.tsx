import { buildFolderTree } from "../../folders/folder-tree";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { documentsApi } from "../../api/documents";
import { ApiRequestError, getApiErrorMessage } from "../../api/errors";
import { Icon } from "../../components/Icon";
import { useDocumentList } from "../../hooks/useDocumentList";
import type { MessageScope } from "../../types/api-v1";
import { foldersApi } from "../../api/folders";
import { useScopedResource } from "../workspaces/useScopedResource";
import "./chat-scope.css";

// null существует только в UI и означает отсутствие выбора. В API его не отправляем.
export type ChatScope = MessageScope;

interface Props {
  workspaceId: string;
  sessionSignal: AbortSignal;
  value: ChatScope | null;
  onChange: (value: ChatScope | null) => void;
  disabled?: boolean;
  onValidationChange?: (value: ChatScope | null, blocked: boolean) => void;
}

interface Verification {
  controller: AbortController;
  busy: boolean;
  again: boolean;
  verify: () => Promise<void>;
}

export function ChatScopeSelector({
  workspaceId,
  sessionSignal,
  value,
  onChange,
  disabled = false,
  onValidationChange,
}: Props) {
  const [opened, setOpened] = useState(false);
  const [query, setQuery] = useState("");
  const [applied, setApplied] = useState("");
  const [error, setError] = useState("");
  const [verification, setVerification] = useState<{
    owner: object;
    value: ChatScope;
    invalid: string[];
    message: string;
    status: "checking" | "valid" | "invalid" | "error";
  } | null>(null);

  const open = opened && !disabled && !sessionSignal.aborted;
  const scope = useMemo(
    () => ({ workspaceId, sessionSignal }),
    [workspaceId, sessionSignal],
  );

  const latest = useRef({ scope, value, onChange, onValidationChange });
  useLayoutEffect(() => {
    latest.current = { scope, value, onChange, onValidationChange };
  }, [scope, value, onChange, onValidationChange]);

  const active = useRef<Verification | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();

  const list = useDocumentList(
    open ? workspaceId : null,
    {
      status: "ready",
      q: applied || undefined,
      limit: 50,
      sort: "filename",
      order: "asc",
    },
    sessionSignal,
  );

  const { reload } = list;
  const [showFolders, setShowFolders] = useState(false);
  const [folderRevision, setFolderRevision] = useState(0);
  const folders = useScopedResource(
    workspaceId,
    sessionSignal,
    folderRevision,
    foldersApi.list,
    (open && showFolders) || value?.type === "folders",
  );
  const folderTree = buildFolderTree(folders.data?.items ?? []);
  const folderIds = value?.type === "folders" ? value.folder_ids : [];
  const folderBlocked =
    value?.type === "folders" &&
    (folders.loading ||
      !!folders.failure ||
      folderIds.some(
        (id) => !folders.data?.items.some((folder) => folder.id === id),
      ));
  useEffect(() => {
    if (value?.type === "folders")
      latest.current.onValidationChange?.(value, folderBlocked);
  }, [value, folderBlocked]);
  const readyDocuments = list.documents.filter(
    (item) => item.status === "ready",
  );
  const ids = value?.type === "documents" ? value.document_ids : [];

  const label =
    sessionSignal.aborted || !value
      ? "Документы не выбраны"
      : value.type === "workspace"
        ? "Все документы пространства"
        : value.type === "folders"
          ? `Выбрано папок: ${value.folder_ids.length}`
          : `Выбрано файлов: ${ids.length}`;

  useEffect(() => {
    const context: Verification = {
      controller: new AbortController(),
      busy: false,
      again: false,
      verify: async () => {},
    };

    active.current = context;

    const current = () =>
      active.current === context &&
      latest.current.scope === scope &&
      !context.controller.signal.aborted;

    const abort = () => context.controller.abort();
    sessionSignal.addEventListener("abort", abort, { once: true });
    if (sessionSignal.aborted) abort();

    context.verify = async () => {
      if (!current()) return;

      context.again = true;
      if (context.busy) return;
      context.busy = true;

      try {
        while (current() && context.again) {
          context.again = false;
          const selected = latest.current.value;
          if (selected?.type !== "documents") continue;
          latest.current.onValidationChange?.(selected, true);
          setVerification({
            owner: scope,
            value: selected,
            invalid: [],
            status: "checking",
            message: "Проверяем выбранные файлы…",
          });

          const invalid = new Set<string>();
          let failure: unknown;

          // Ограничиваем параллельность: в выборе может быть до 100 документов.
          for (
            let offset = 0;
            offset < selected.document_ids.length && current();
            offset += 4
          ) {
            await Promise.all(
              selected.document_ids
                .slice(offset, offset + 4)
                .map(async (documentId) => {
                  try {
                    const document = await documentsApi.getDocument(
                      workspaceId,
                      documentId,
                      context.controller.signal,
                    );

                    if (document.status !== "ready") invalid.add(documentId);
                  } catch (reason) {
                    if (
                      reason instanceof ApiRequestError &&
                      [403, 404].includes(reason.status)
                    )
                      invalid.add(documentId);
                    else failure = reason;
                  }
                }),
            );
          }

          if (!current()) return;

          // Поздняя проверка не заменяет новый выбор и не подтверждает его.
          if (latest.current.value !== selected) {
            context.again = true;
            continue;
          }
          const blocked = invalid.size > 0 || failure !== undefined;
          setVerification({
            owner: scope,
            value: selected,
            invalid: [...invalid],
            status: invalid.size
              ? "invalid"
              : failure !== undefined
                ? "error"
                : "valid",
            message: invalid.size
              ? "Часть выбранных файлов недоступна. Измените выбор или подтвердите их исключение перед отправкой."
              : failure !== undefined
                ? getApiErrorMessage(
                    failure,
                    "Не удалось проверить выбранные файлы. Попробуйте снова.",
                  )
                : "",
          });
          latest.current.onValidationChange?.(selected, blocked);
        }
      } finally {
        context.busy = false;
      }
    };

    return () => {
      sessionSignal.removeEventListener("abort", abort);
      abort();
      if (active.current === context) active.current = null;
    };
  }, [scope, workspaceId, sessionSignal]);

  useEffect(() => {
    if (value?.type === "documents") void active.current?.verify();
    else if (value?.type !== "folders")
      latest.current.onValidationChange?.(value, false);
  }, [scope, value]);

  useEffect(() => {
    if (open) void active.current?.verify();
  }, [open, scope]);

  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) {
        setFolderRevision((v) => v + 1);
        reload();
        void active.current?.verify();
      }
    };

    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);

    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [reload]);

  useEffect(() => {
    if (!open) return;

    const outside = (event: PointerEvent) => {
      if (
        event.target instanceof Node &&
        !container.current?.contains(event.target)
      )
        setOpened(false);
    };

    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpened(false);
        button.current?.focus();
      }
    };

    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);

    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  function toggle(documentId: string) {
    const next = ids.includes(documentId)
      ? ids.filter((item) => item !== documentId)
      : [...ids, documentId];

    if (next.length > 100) return;

    // Снятие последней галочки оставляет пустой выбор.
    onChange(next.length ? { type: "documents", document_ids: next } : null);
  }

  return (
    <div className="search-scope chat-scope" ref={container}>
      <button
        type="button"
        className="search-scope-button"
        ref={button}
        disabled={disabled || sessionSignal.aborted}
        aria-label={`Область поиска: ${label}`}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => {
          if (!open) {
            setQuery("");
            setApplied("");
          }
          setOpened(!open);
        }}
      >
        <span>{label}</span>
        <Icon
          name="chevron-down"
          size={16}
          className={open ? "search-scope-chevron--open" : ""}
        />
      </button>

      {folderBlocked && (
        <p role={folders.loading ? "status" : "alert"}>
          {folders.loading
            ? "Проверяем выбранные папки…"
            : "Не удалось подтвердить выбранные папки. Проверьте выбор."}{" "}
          {!folders.loading && (
            <button onClick={() => setFolderRevision((v) => v + 1)}>
              Проверить папки снова
            </button>
          )}
        </p>
      )}
      {/* Предупреждение видно и при закрытом селекторе. Выбор меняется только явно. */}
      {!sessionSignal.aborted &&
        verification?.owner === scope &&
        verification.value === value &&
        verification.status !== "valid" && (
          <div
            className="chat-scope-warning"
            role={verification.status === "checking" ? "status" : "alert"}
          >
            <p>{verification.message}</p>
            {verification.status === "invalid" && (
              <button
                type="button"
                className="upload-cancel-button"
                disabled={disabled}
                onClick={() => {
                  if (value?.type !== "documents") return;
                  const remaining = value.document_ids.filter(
                    (id) => !verification.invalid.includes(id),
                  );
                  onChange(
                    remaining.length
                      ? { type: "documents", document_ids: remaining }
                      : null,
                  );
                }}
              >
                Убрать недоступные файлы
              </button>
            )}
            {verification.status === "error" && (
              <button
                type="button"
                className="upload-cancel-button"
                disabled={disabled}
                onClick={() => void active.current?.verify()}
              >
                Проверить выбор снова
              </button>
            )}
          </div>
        )}

      {open && (
        <div
          id={id}
          className="search-scope-dropdown"
          role="group"
          aria-label="Документы для вопроса"
        >
          <button
            type="button"
            className="search-scope-all"
            aria-pressed={value?.type === "workspace"}
            onClick={() => {
              setError("");
              onChange({ type: "workspace" });
            }}
          >
            <span className="search-scope-all-mark" aria-hidden="true">
              {value?.type === "workspace" && <Icon name="check" size={16} />}
            </span>
            Все документы пространства
          </button>

          <div className="search-scope-divider" role="separator" />

          <button
            type="button"
            aria-expanded={showFolders}
            onClick={() => {
              setShowFolders((v) => !v);
              setFolderRevision((v) => v + 1);
            }}
          >
            Выбрать папки
          </button>
          {showFolders && (
            <fieldset>
              <legend>Папки для вопроса</legend>
              {folders.failure && (
                <p role="alert">
                  Не удалось загрузить папки.{" "}
                  <button onClick={() => setFolderRevision((v) => v + 1)}>
                    Повторить
                  </button>
                </p>
              )}
              {folders.loading && <p role="status">Загружаем папки…</p>}
              {folders.data?.items.map((folder) => (
                <label key={folder.id}>
                  <input
                    type="checkbox"
                    checked={folderIds.includes(folder.id)}
                    disabled={
                      !folderIds.includes(folder.id) && folderIds.length >= 20
                    }
                    onChange={(event) => {
                      const ids = event.target.checked
                        ? [...folderIds, folder.id]
                        : folderIds.filter((id) => id !== folder.id);
                      onChange(
                        ids.length
                          ? {
                              type: "folders",
                              folder_ids: ids,
                              include_subfolders:
                                value?.type === "folders" &&
                                value.include_subfolders,
                            }
                          : null,
                      );
                    }}
                  />
                  {folderTree
                    .path(folder.id)
                    .map((item) => item.name)
                    .join(" / ")}
                </label>
              ))}
              {value?.type === "folders" && (
                <>
                  <label>
                    <input
                      type="checkbox"
                      checked={value.include_subfolders}
                      onChange={(event) =>
                        onChange({
                          ...value,
                          include_subfolders: event.target.checked,
                        })
                      }
                    />
                    Включить вложенные папки
                  </label>
                  <button onClick={() => onChange(null)}>
                    Сбросить выбор папок
                  </button>
                </>
              )}
            </fieldset>
          )}
          <form
            className="chat-scope-search"
            onSubmit={(event) => {
              event.preventDefault();

              if (Array.from(query.trim()).length > 100) {
                setError("Поиск — до 100 символов.");
                return;
              }

              setError("");
              setApplied(query.trim());
            }}
          >
            <label className="search-scope-search">
              <span className="visually-hidden">Поиск файлов для выбора</span>
              <input
                type="search"
                placeholder="Найти файл"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            <button type="submit" className="upload-cancel-button">
              Найти
            </button>
          </form>

          {error && (
            <p role="alert" className="search-scope-empty">
              {error}
            </p>
          )}

          {ids.length >= 100 && (
            <p className="search-scope-empty">
              Выбрано 100 файлов — это максимум.
            </p>
          )}

          <div className="search-scope-files">
            {list.isLoading ? (
              <p role="status" className="search-scope-empty">
                Загружаем файлы…
              </p>
            ) : list.error ? (
              <div role="alert" className="search-scope-empty">
                <p>{list.error}</p>
                <button
                  type="button"
                  className="upload-cancel-button"
                  onClick={reload}
                >
                  Повторить
                </button>
              </div>
            ) : (
              <>
                {readyDocuments.map((document) => (
                  <label className="search-scope-file" key={document.id}>
                    <input
                      type="checkbox"
                      checked={ids.includes(document.id)}
                      disabled={ids.length >= 100 && !ids.includes(document.id)}
                      onChange={() => toggle(document.id)}
                    />
                    <span title={document.filename}>{document.filename}</span>
                  </label>
                ))}

                {readyDocuments.length === 0 && (
                  <p className="search-scope-empty">
                    {applied
                      ? "Файлы не найдены."
                      : "Готовых документов пока нет."}
                  </p>
                )}

                {list.loadMoreError && (
                  <p role="alert" className="search-scope-empty">
                    {list.loadMoreError}
                  </p>
                )}

                {list.hasMore && (
                  <button
                    type="button"
                    className="upload-cancel-button"
                    disabled={list.isLoadingMore}
                    onClick={() => void list.loadMore()}
                  >
                    {list.isLoadingMore ? "Загружаем…" : "Показать ещё файлы"}
                  </button>
                )}
              </>
            )}
          </div>

          {value && (
            <button
              type="button"
              className="chat-scope-clear"
              onClick={() => onChange(null)}
            >
              Очистить выбор
            </button>
          )}
        </div>
      )}
    </div>
  );
}
