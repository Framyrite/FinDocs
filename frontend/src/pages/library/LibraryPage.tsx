import { DocumentPreview } from "../preview/DocumentPreview";
import { foldersApi } from "../../api/folders";
import { useScopedResource } from "../workspaces/useScopedResource";
import { DocumentEditor, ReprocessButton } from "./DocumentEditor";
import { FolderBrowser } from "../../folders/FolderBrowser";
import { useParams } from "react-router-dom";
import { useContext } from "react";
import { WorkspaceContext } from "../../workspaces/workspace-context";
import { formatFileSize } from "../../utils/format-file-size";
import { useEffect, useRef, useState } from "react";
import { useAuth } from "../../auth/auth-context";
import { Icon } from "../../components/Icon";
import { UploadButton } from "../../components/UploadButton";
import { useCurrentWorkspace } from "../../hooks/useCurrentWorkspace";
import { useDocumentList } from "../../hooks/useDocumentList";
import type { DocumentFilters } from "../../hooks/useDocumentList";
import { useDocumentActions } from "../../hooks/useDocumentActions";
import { useDocumentPolling } from "../../hooks/useDocumentPolling";
import type { Document, DocumentStatus } from "../../types/api-v1";
import { LibraryFilters } from "./LibraryFilters";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import "../../App.css";
import "./library.css";

function dismissDisclosure(event: React.FocusEvent<HTMLDetailsElement>) {
  if (!event.currentTarget.contains(event.relatedTarget))
    event.currentTarget.open = false;
}

function closeOnEscape(event: React.KeyboardEvent<HTMLDetailsElement>) {
  if (event.key === "Escape") {
    event.currentTarget.open = false;
    event.currentTarget.querySelector("summary")?.focus();
  }
}

const labels: Record<DocumentStatus, string> = {
  uploaded: "В очереди",
  processing: "Обрабатывается",
  ready: "Готов",
  error: "Ошибка",
};

interface DeleteConfirmationProps {
  document: Document;
  busy: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: () => void;
}

function DeleteConfirmation({
  document,
  busy,
  error,
  onCancel,
  onConfirm,
}: DeleteConfirmationProps) {
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();

    return () => element?.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className="upload-dialog library-confirm"
      aria-labelledby="delete-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <h2 id="delete-title">Удалить документ?</h2>

      <p className="library-filename">
        «{document.filename}» будет удалён из библиотеки.
      </p>

      {error && (
        <p role="alert" className="document-error">
          {error}
        </p>
      )}

      <div className="library-confirm-actions">
        <button
          type="button"
          className="upload-cancel-button"
          autoFocus
          disabled={busy}
          onClick={onCancel}
        >
          Отмена
        </button>

        <button
          type="button"
          className="upload-button"
          disabled={busy}
          onClick={onConfirm}
        >
          {busy ? "Удаляем…" : "Удалить"}
        </button>
      </div>
    </dialog>
  );
}

// Ключ сбрасывает локальные фильтры, диалоги и документы при смене сессии.
export function LibraryPage() {
  const { session, sessionSignal, sessionVersion } = useAuth();

  const inherited = useContext(WorkspaceContext);
  const { workspaceId: routeId } = useParams();
  const workspaceId = routeId ?? session?.personal_workspace_id;
  const privateSignal = inherited?.contentSignal ?? sessionSignal;
  if (!session || !workspaceId || privateSignal.aborted) return null;

  return (
    <LibraryWorkspace
      key={`${sessionVersion}:${workspaceId}`}
      workspaceId={workspaceId}
      sessionSignal={privateSignal}
    />
  );
}

function LibraryWorkspace({
  workspaceId,
  sessionSignal,
}: {
  workspaceId: string;
  sessionSignal: AbortSignal;
}) {
  const [filters, setFilters] = useState<DocumentFilters>({});
  const [updates, setUpdates] = useState<Record<string, Document>>({});
  const [removed, setRemoved] = useState<Record<string, boolean>>({});
  const [preview, setPreview] = useState<{
    id: string;
    signal: AbortSignal;
  } | null>(null);
  const [editing, setEditing] = useState<Document | null>(null);
  const [deleting, setDeleting] = useState<Document | null>(null);

  const workspace = useCurrentWorkspace(workspaceId, sessionSignal);
  const readableId = workspace.canRead ? workspace.workspace!.id : null;
  const [folder, setFolder] = useState<string | null | undefined>(undefined);
  const [folderRevision, setFolderRevision] = useState(0);
  const folders = useScopedResource(
    readableId ?? "",
    sessionSignal,
    folderRevision,
    foldersApi.list,
    Boolean(readableId),
  );
  const list = useDocumentList(
    readableId,
    { ...filters, folder_id: folder === null ? "root" : folder },
    sessionSignal,
  );

  function invalidate(id: string) {
    setRemoved((previous) => ({ ...previous, [id]: true }));

    setUpdates((previous) => {
      const next = { ...previous };
      delete next[id];
      return next;
    });

    setDeleting((previous) => (previous?.id === id ? null : previous));
  }

  function unavailable(id: string) {
    invalidate(id);
    list.reload();
    void workspace.refresh();
  }

  const polling = useDocumentPolling({
    workspaceId: readableId,
    sessionSignal,
    onDocument: (document) => {
      setUpdates((previous) => {
        const known = previous[document.id];

        return known && known.version > document.version
          ? previous
          : { ...previous, [document.id]: document };
      });

      // Только сервер решает состав выборки и порядок строк.
      // При смене статуса перечитываем список, если действует фильтр статуса.
      if (filters.status) {
        const previous =
          updates[document.id] ??
          list.documents.find((item) => item.id === document.id);

        if (!previous || previous.status !== document.status) list.reload();
      }
    },
    onUnavailable: unavailable,
  });

  const { observe, forget } = polling;

  useEffect(() => observe(list.documents), [observe, list.documents]);

  const actions = useDocumentActions({
    folderId: folder ?? undefined,
    workspace: workspace.canRead ? workspace.workspace : null,
    sessionSignal,
    onUploaded: (document) => {
      observe([document]);
      setFolderRevision((value) => value + 1);
    },
    onUnavailable: (id) => {
      forget(id);
      invalidate(id);
    },
    reloadDocuments: list.reload,
    refreshWorkspace: workspace.refresh,
  });

  function documentUpdated(document: Document) {
    setFolderRevision((value) => value + 1);
    setUpdates((previous) =>
      previous[document.id] && previous[document.id].version > document.version
        ? previous
        : { ...previous, [document.id]: document },
    );
    observe([document]);
    list.reload();
    void workspace.refresh();
  }
  // Polling может получить более свежую версию раньше следующего списка.
  // При равной версии предпочитаем список с актуальными серверными правами.
  const documents = list.documents
    .filter((item) => !removed[item.id])
    .map((item) =>
      updates[item.id]?.version > item.version ? updates[item.id] : item,
    )
    .filter((item) => !filters.status || item.status === filters.status);

  const previewDocument =
    preview?.signal === sessionSignal
      ? documents.find(
          (item) => item.id === preview.id && item.status === "ready",
        )
      : undefined;

  // После отзыва доступа содержимое пространства сразу скрывается.
  const readable = workspace.canRead && !sessionSignal.aborted;
  const usage = workspace.workspace?.usage;
  const hasFilters = Boolean(
    filters.q || filters.status || filters.created_from || filters.created_to,
  );
  const warning =
    actions.syncError || polling.syncError || workspace.refreshError;

  return (
    <div className="app-shell library-page">
      <WorkspaceHeader
        workspaceId={workspaceId}
        sessionSignal={sessionSignal}
        tab="library"
        canRead={workspace.canRead}
        canWrite={workspace.workspace?.status === "active"}
      />

      <main className="app-workspace" aria-label="Библиотека документов">
        {workspace.isLoading ? (
          <p role="status">Открываем библиотеку…</p>
        ) : !readable ? (
          <div className="documents-empty" role="alert">
            <h2>Библиотека недоступна</h2>
            <p>
              {workspace.error || "Нет доступа к содержимому пространства."}
            </p>
            <button className="upload-cancel-button" onClick={workspace.reload}>
              Повторить
            </button>
          </div>
        ) : (
          <section className="documents-panel" aria-label="Список документов">
            <div className="documents-toolbar">
              {previewDocument && (
                <DocumentPreview
                  workspaceId={workspaceId}
                  documentId={previewDocument.id}
                  filename={previewDocument.filename}
                  signal={sessionSignal}
                  onClose={() => setPreview(null)}
                />
              )}
              {editing && (
                <DocumentEditor
                  document={editing}
                  signal={sessionSignal}
                  onUpdated={documentUpdated}
                  onClose={() => setEditing(null)}
                />
              )}
              <h1 className="library-title">
                {workspace.workspace?.kind === "shared"
                  ? "Документы пространства"
                  : "Мои документы"}
              </h1>

              <button
                type="button"
                className="upload-cancel-button library-folders"
                disabled={actions.uploading}
                aria-expanded={folder !== undefined}
                onClick={() =>
                  setFolder(folder === undefined ? null : undefined)
                }
              >
                <svg
                  aria-hidden="true"
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinejoin="round"
                >
                  <path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
                </svg>
                {folder === undefined ? "Папки" : "Все документы"}
              </button>
              <UploadButton
                onUpload={actions.upload}
                disabled={!workspace.canUpload || actions.uploading}
              />
            </div>

            {workspace.workspace?.status === "archived" && (
              <p role="status" className="library-message">
                Пространство в архиве. Доступно только чтение.
              </p>
            )}
            {workspace.workspace?.status === "active" &&
              !workspace.canUpload &&
              workspace.canEdit && (
                <p role="alert" className="library-message">
                  Лимит пространства исчерпан. Удалите ненужные документы.
                </p>
              )}

            {workspace.workspace?.my_role === "viewer" && (
              <p role="status" className="library-message">
                Роль «Читатель»: можно читать документы и задавать вопросы.
                Изменение библиотеки недоступно.
              </p>
            )}

            {folder !== undefined && readableId && (
              <FolderBrowser
                workspace={readableId}
                signal={sessionSignal}
                selected={folder}
                revisionKey={folderRevision}
                onChanged={() => {
                  setFolderRevision((value) => value + 1);
                  list.reload();
                }}
                onSelect={setFolder}
                canEdit={workspace.canEdit}
              />
            )}
            <LibraryFilters onChange={setFilters} />

            {warning && (
              <div role="alert" className="library-message">
                {warning}{" "}
                <button
                  className="upload-cancel-button"
                  onClick={() => window.location.reload()}
                >
                  Перезагрузить страницу
                </button>
              </div>
            )}

            {actions.notice && (
              <p role="status" className="library-message">
                {actions.notice}
              </p>
            )}

            {list.isLoading ? (
              <div className="documents-empty" role="status">
                Загружаем документы…
              </div>
            ) : list.error ? (
              <div className="documents-empty" role="alert">
                <p>{list.error}</p>
                <button className="upload-cancel-button" onClick={list.reload}>
                  Повторить
                </button>
              </div>
            ) : documents.length === 0 ? (
              <div className="documents-empty">
                <h2>
                  {hasFilters
                    ? "Документы не найдены"
                    : "Здесь будут ваши документы"}
                </h2>
                <p>
                  {hasFilters
                    ? "Измените или сбросьте фильтры."
                    : "Загрузите текстовые материалы для работы с ними."}
                </p>
              </div>
            ) : (
              <div role="table" aria-label="Документы">
                <div role="rowgroup">
                  <div className="documents-columns" role="row">
                    <div role="columnheader">Название документа</div>
                    <div role="columnheader">Статус</div>
                    <div role="columnheader">Дата загрузки</div>
                    <div
                      role="columnheader"
                      className="documents-actions-heading"
                    >
                      <span className="visually-hidden">Действия</span>
                    </div>
                  </div>
                </div>

                <div role="rowgroup">
                  {documents.map((document) => (
                    <div key={document.id} className="document-row" role="row">
                      <div className="document-name-cell" role="cell">
                        <span className="document-file-icon">
                          <Icon name="file-description" size={21} />
                        </span>

                        <div className="document-name-content">
                          <button
                            className="document-name library-download"
                            title={`Скачать ${document.filename}`}
                            disabled={
                              actions.downloadingIds.includes(document.id) ||
                              actions.deletingIds.includes(document.id)
                            }
                            onClick={() => void actions.download(document)}
                          >
                            {document.filename}
                          </button>

                          <p className="document-size">
                            {document.format.toUpperCase()} ·{" "}
                            {formatFileSize(document.size_bytes)}
                            {document.page_count !== null
                              ? ` · Страниц: ${document.page_count}`
                              : ""}
                            {document.uploaded_by.deleted
                              ? " · Удалённый пользователь"
                              : ` · ${document.uploaded_by.display_name}`}
                            {actions.downloadingIds.includes(document.id)
                              ? " · Скачиваем…"
                              : ""}
                          </p>

                          {document.folder_id && (
                            <p className="document-size">
                              {folders.data?.items.find(
                                (folder) => folder.id === document.folder_id,
                              )?.name ??
                                (folders.failure
                                  ? "Папка недоступна"
                                  : "Загружаем папку…")}
                            </p>
                          )}
                          {document.status === "ready" && (
                            <button
                              type="button"
                              className="library-open-preview"
                              aria-haspopup="dialog"
                              aria-label={`Открыть ${document.filename}`}
                              disabled={actions.deletingIds.includes(
                                document.id,
                              )}
                              onClick={() =>
                                setPreview({
                                  id: document.id,
                                  signal: sessionSignal,
                                })
                              }
                            >
                              Открыть
                            </button>
                          )}
                          {actions.errors[document.id] && (
                            <p role="alert" className="document-error">
                              {actions.errors[document.id]}
                            </p>
                          )}
                        </div>
                      </div>

                      <div className="document-status-cell" role="cell">
                        <span
                          className={`document-status document-status--${
                            document.status === "ready"
                              ? "ready"
                              : document.status === "error"
                                ? "error"
                                : "processing"
                          }`}
                        >
                          <Icon
                            name={
                              document.status === "ready"
                                ? "check"
                                : document.status === "error"
                                  ? "alert-triangle"
                                  : "loader-2"
                            }
                            size={16}
                            className={
                              document.status === "processing"
                                ? "document-status-icon--spinning"
                                : ""
                            }
                          />
                          {labels[document.status]}
                          {document.operation?.state === "failed"
                            ? " · обновление не удалось"
                            : document.operation
                              ? " · обновляется"
                              : ""}
                        </span>

                        {document.status === "error" && (
                          <p className="document-error">
                            {document.error_message ||
                              "Не удалось обработать документ."}
                          </p>
                        )}

                        {document.operation?.error_message && (
                          <p className="document-error">
                            {document.operation.error_message}
                          </p>
                        )}
                        {document.warnings.map((warning, index) => (
                          <p key={index}>
                            {warning.code === "pages_without_text"
                              ? `Страницы без текста: ${warning.pages.join(", ")}`
                              : warning.code === "content_truncated"
                                ? "Объём извлечённого текста ограничен."
                                : "Неподдерживаемые элементы пропущены."}
                          </p>
                        ))}
                        {polling.pollingErrors[document.id] && (
                          <div className="document-polling-error" role="status">
                            <span>{polling.pollingErrors[document.id]}</span>
                            <button onClick={() => polling.retry(document.id)}>
                              Повторить проверку
                            </button>
                          </div>
                        )}
                      </div>

                      <div className="document-date" role="cell">
                        <time dateTime={document.created_at}>
                          {new Date(document.created_at).toLocaleString(
                            "ru-RU",
                            {
                              day: "numeric",
                              month: "long",
                              hour: "2-digit",
                              minute: "2-digit",
                            },
                          )}
                        </time>
                      </div>

                      <div className="document-actions" role="cell">
                        {workspace.canEdit && (
                          <details
                            className="document-menu-wrapper"
                            name="document-actions"
                            onBlur={dismissDisclosure}
                            onKeyDown={closeOnEscape}
                          >
                            <summary
                              className="document-menu-button"
                              aria-label={`Действия с документом ${document.filename}`}
                            >
                              <Icon name="dots-vertical" />
                            </summary>
                            <div className="document-menu">
                              <button
                                className="upload-cancel-button"
                                onClick={(event) => {
                                  const menu =
                                    event.currentTarget.closest("details");
                                  if (menu) {
                                    menu.open = false;
                                    menu.querySelector("summary")?.focus();
                                  }
                                  setEditing(document);
                                }}
                              >
                                Изменить документ
                              </button>
                              <ReprocessButton
                                document={document}
                                signal={sessionSignal}
                                onUpdated={documentUpdated}
                              />
                            </div>
                          </details>
                        )}
                        {document.can_delete && workspace.canEdit && (
                          <button
                            className="document-menu-button"
                            aria-label={`Удалить ${document.filename}`}
                            disabled={actions.deletingIds.includes(document.id)}
                            onClick={() => setDeleting(document)}
                          >
                            <Icon name="trash" size={20} />
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {!list.isLoading && !list.error && (
              <footer
                className="library-pagination"
                aria-label="Итоги списка документов"
              >
                <span>Найдено: {list.total}</span>

                {list.loadMoreError && <p role="alert">{list.loadMoreError}</p>}

                {list.hasMore && (
                  <button
                    className="upload-cancel-button"
                    disabled={list.isLoadingMore}
                    onClick={() => void list.loadMore()}
                  >
                    {list.isLoadingMore
                      ? "Загружаем…"
                      : list.loadMoreError
                        ? "Повторить загрузку"
                        : "Показать ещё"}
                  </button>
                )}
                <details
                  className="library-limits"
                  onBlur={dismissDisclosure}
                  onKeyDown={closeOnEscape}
                >
                  <summary
                    aria-label="Информация о загрузке и хранилище"
                    title="Информация о загрузке и хранилище"
                  >
                    <Icon name="info" size={19} />
                  </summary>
                  <div className="library-limits-content">
                    <p>TXT до 10 МиБ · PDF до 50 МиБ · DOCX до 20 МиБ</p>
                    {usage && (
                      <p>
                        Документы: {usage.document_count} из{" "}
                        {usage.document_limit}
                        <br />
                        Занято {formatFileSize(usage.storage_bytes)} из{" "}
                        {formatFileSize(usage.storage_limit_bytes)}
                      </p>
                    )}
                  </div>
                </details>
              </footer>
            )}

            {deleting && (
              <DeleteConfirmation
                document={deleting}
                busy={actions.deletingIds.includes(deleting.id)}
                error={actions.errors[deleting.id]}
                onCancel={() => setDeleting(null)}
                onConfirm={() => {
                  void actions.remove(deleting);
                }}
              />
            )}
          </section>
        )}
      </main>
    </div>
  );
}
