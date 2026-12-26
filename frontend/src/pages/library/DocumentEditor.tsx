import { buildFolderTree } from "../../folders/folder-tree";
import { useEffect, useRef, useState } from "react";
import { documentsApi } from "../../api/documents";
import { foldersApi } from "../../api/folders";
import { ApiProblem } from "../../components/ApiProblem";
import { useScopedResource } from "../workspaces/useScopedResource";
import { useWorkspaceOperation } from "../workspaces/useWorkspaceOperation";
import type { Document } from "../../types/api-v1";

export function DocumentEditor({
  document,
  signal,
  onUpdated,
  onClose,
}: {
  document: Document;
  signal: AbortSignal;
  onUpdated: (document: Document) => void;
  onClose: () => void;
}) {
  const [current, setCurrent] = useState(document);
  const [validation, setValidation] = useState("");
  const folders = useScopedResource(
    document.workspace_id,
    signal,
    0,
    foldersApi.list,
  );
  const tree = buildFolderTree(folders.data?.items ?? []);
  const dialog = useRef<HTMLDialogElement>(null);
  const operation = useWorkspaceOperation(signal, async (requestSignal) => {
    const fresh = await documentsApi.getDocument(
      document.workspace_id,
      document.id,
      requestSignal,
    );
    if (!requestSignal.aborted) {
      setCurrent(fresh);
      onUpdated(fresh);
    }
  });
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="upload-dialog workspace-dialog"
      aria-labelledby="edit-document-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!operation.busy) onClose();
      }}
    >
      <h2 id="edit-document-title">Изменить документ</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          const filename = String(data.get("filename") ?? "").trim();
          if (!filename || Array.from(filename).length > 255) {
            setValidation("Имя должно содержать от 1 до 255 символов.");
            return;
          }
          if (folders.loading || folders.failure) return;
          const folder_id = String(data.get("folder") ?? "") || null;
          if (
            folder_id &&
            !folders.data?.items.some((folder) => folder.id === folder_id)
          ) {
            setValidation("Папка недоступна. Обновите список.");
            return;
          }
          const patch = {
            version: current.version,
            ...(filename !== document.filename ? { filename } : {}),
            ...(folder_id !== document.folder_id ? { folder_id } : {}),
          };
          if (!("filename" in patch) && !("folder_id" in patch)) {
            setValidation("Измените имя документа или выберите другую папку.");
            return;
          }
          setValidation("");
          void operation
            .run(async (requestSignal) => {
              const updated = await documentsApi.updateDocument(
                current.workspace_id,
                current.id,
                patch,
                requestSignal,
              );
              if (!requestSignal.aborted) onUpdated(updated);
            })
            .then((done) => {
              if (done) onClose();
            });
        }}
      >
        <label>
          Имя документа
          <input
            name="filename"
            defaultValue={document.filename}
            disabled={operation.busy}
            required
          />
        </label>
        <label>
          Папка
          <select
            name="folder"
            defaultValue={document.folder_id ?? ""}
            disabled={operation.busy || folders.loading || !!folders.failure}
          >
            <option value="">Без папки</option>
            {document.folder_id &&
              folders.data &&
              !tree.byId.has(document.folder_id) && (
                <option value={document.folder_id} disabled>
                  Папка недоступна
                </option>
              )}
            {folders.data?.items.map((folder) => (
              <option key={folder.id} value={folder.id}>
                {tree
                  .path(folder.id)
                  .map((item) => item.name)
                  .join(" / ")}
              </option>
            ))}
          </select>
        </label>
        {validation && <p role="alert">{validation}</p>}
        <ApiProblem
          failure={folders.failure}
          fallback="Не удалось загрузить папки."
        />
        <ApiProblem
          failure={operation.failure}
          fallback="Не удалось изменить документ."
        />
        <div className="workspace-actions">
          <button
            className="upload-button"
            disabled={operation.busy || folders.loading || !!folders.failure}
          >
            Сохранить
          </button>
          <button
            type="button"
            className="upload-cancel-button"
            disabled={operation.busy}
            onClick={onClose}
          >
            Отмена
          </button>
        </div>
      </form>
    </dialog>
  );
}

export function ReprocessButton({
  document,
  signal,
  onUpdated,
}: {
  document: Document;
  signal: AbortSignal;
  onUpdated: (document: Document) => void;
}) {
  const operation = useWorkspaceOperation(signal, async (requestSignal) => {
    const fresh = await documentsApi.getDocument(
      document.workspace_id,
      document.id,
      requestSignal,
    );
    if (!requestSignal.aborted) onUpdated(fresh);
  });
  return (
    <>
      <button
        type="button"
        className="upload-cancel-button"
        disabled={
          operation.busy ||
          document.operation?.state === "queued" ||
          document.operation?.state === "running" ||
          document.status === "uploaded" ||
          document.status === "processing"
        }
        onClick={() => {
          void operation.run(async (requestSignal) => {
            const updated = await documentsApi.reprocessDocument(
              document.workspace_id,
              document.id,
              requestSignal,
            );
            if (!requestSignal.aborted) onUpdated(updated);
          }, "Поставлено в очередь.");
        }}
      >
        Повторить обработку
      </button>
      <ApiProblem
        failure={operation.failure}
        fallback="Не удалось повторить обработку."
      />
    </>
  );
}
