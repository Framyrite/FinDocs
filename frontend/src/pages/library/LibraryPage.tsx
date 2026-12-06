import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { getApiErrorMessage } from "../../api/errors";
import { useAuth } from "../../auth/auth-context";
import { getPersonalLibraryPath } from "../../auth/auth-navigation";
import { Icon } from "../../components/Icon";
import { UploadButton } from "../../components/UploadButton";
import { usePersonalWorkspace } from "../../hooks/usePersonalWorkspace";
import { useDocumentList } from "../../hooks/useDocumentList";
import type { DocumentFilters } from "../../hooks/useDocumentList";
import { useDocumentActions } from "../../hooks/useDocumentActions";
import { useDocumentPolling } from "../../hooks/useDocumentPolling";
import type { Document, DocumentStatus } from "../../types/api-v1";
import brandMark from "../../assets/logo.png";
import { LibraryFilters } from "./LibraryFilters";
import "../../App.css";
import "./library.css";

const labels: Record<DocumentStatus, string> = {
  uploaded: "В очереди",
  processing: "Обрабатывается",
  ready: "Готов",
  error: "Ошибка",
};

function size(bytes: number) {
  if (bytes < 1024 * 1024) {
    return `${Math.ceil(bytes / 1024).toLocaleString("ru-RU")} КиБ`;
  }

  return `${(bytes / 1024 / 1024).toLocaleString("ru-RU", {
    maximumFractionDigits: 2,
  })} МиБ`;
}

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

  if (!session || sessionSignal.aborted) return null;

  return (
    <LibraryWorkspace
      key={`${sessionVersion}:${session.personal_workspace_id}`}
      workspaceId={session.personal_workspace_id}
      sessionSignal={sessionSignal}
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
  const { logout, isSubmitting } = useAuth();

  const [logoutError, setLogoutError] = useState("");
  const [filters, setFilters] = useState<DocumentFilters>({});
  const [updates, setUpdates] = useState<Record<string, Document>>({});
  const [removed, setRemoved] = useState<Record<string, boolean>>({});
  const [deleting, setDeleting] = useState<Document | null>(null);

  const workspace = usePersonalWorkspace(workspaceId, sessionSignal);
  const readableId = workspace.canRead ? workspace.workspace!.id : null;
  const list = useDocumentList(readableId, filters, sessionSignal);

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
    workspace: workspace.canRead ? workspace.workspace : null,
    sessionSignal,
    onUploaded: (document) => observe([document]),
    onUnavailable: (id) => {
      forget(id);
      invalidate(id);
    },
    reloadDocuments: list.reload,
    refreshWorkspace: workspace.refresh,
  });

  // Polling может получить более свежую версию раньше следующего списка.
  // При равной версии предпочитаем список с актуальными серверными правами.
  const documents = list.documents
    .filter((item) => !removed[item.id])
    .map((item) =>
      updates[item.id]?.version > item.version ? updates[item.id] : item,
    )
    .filter((item) => !filters.status || item.status === filters.status);

  async function signOut() {
    setLogoutError("");

    try {
      await logout();
    } catch (error) {
      if (!sessionSignal.aborted) {
        setLogoutError(
          getApiErrorMessage(error, "Не удалось выйти. Попробуйте снова."),
        );
      }
    }
  }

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
      <header className="app-header">
        <Link
          className="brand"
          to={getPersonalLibraryPath(workspaceId)}
          aria-label="FinDocs — библиотека"
        >
          <img className="brand-symbol" src={brandMark} alt="" />

          <span className="brand-copy">
            <span className="brand-wordmark">
              <span className="brand-fin">Fin</span>
              <span className="brand-docs">Docs</span>
            </span>

            <span className="brand-tagline">
              FinDocs · Учитесь с опорой на факты
            </span>
          </span>
        </Link>

        <nav className="main-nav" aria-label="Основная навигация">
          <Link
            className="nav-tab nav-tab--active"
            aria-current="page"
            to={getPersonalLibraryPath(workspaceId)}
          >
            <Icon name="files" size={18} />
            Мои документы
          </Link>
        </nav>

        <button
          className="upload-cancel-button library-signout"
          disabled={isSubmitting}
          onClick={() => void signOut()}
        >
          {isSubmitting ? "Выходим…" : "Выйти"}
        </button>
      </header>

      <main className="app-workspace" aria-label="Библиотека документов">
        {logoutError && (
          <p role="alert" className="library-message">
            {logoutError}
          </p>
        )}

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
              <div className="library-usage">
                <span>TXT · до 10 МиБ на файл</span>

                {usage && (
                  <span>
                    Документы: {usage.document_count} из {usage.document_limit}
                    {" · "}Место: {size(usage.storage_bytes)} из{" "}
                    {size(usage.storage_limit_bytes)}
                  </span>
                )}

                {workspace.workspace?.status === "archived" && (
                  <p>Пространство в архиве. Доступно только чтение.</p>
                )}

                {workspace.workspace?.status === "active" &&
                  !workspace.canUpload && (
                    <p>
                      Лимит пространства исчерпан. Удалите ненужные документы.
                    </p>
                  )}
              </div>

              <UploadButton
                onUpload={actions.upload}
                disabled={!workspace.canUpload || actions.uploading}
              />
            </div>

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
                            {size(document.size_bytes)}
                            {actions.downloadingIds.includes(document.id)
                              ? " · Скачиваем…"
                              : ""}
                          </p>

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
                        </span>

                        {document.status === "error" && (
                          <p className="document-error">
                            {document.error_message ||
                              "Не удалось обработать документ."}
                          </p>
                        )}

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
                        {document.can_delete &&
                          workspace.workspace?.status === "active" && (
                            <button
                              className="document-menu-button"
                              aria-label={`Удалить ${document.filename}`}
                              disabled={actions.deletingIds.includes(
                                document.id,
                              )}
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
              <div className="library-pagination">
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
              </div>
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
