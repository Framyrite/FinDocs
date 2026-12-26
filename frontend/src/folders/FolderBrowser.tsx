import { useEffect, useState } from "react";
import { foldersApi } from "../api/folders";
import { ApiProblem } from "../components/ApiProblem";
import { useScopedResource } from "../pages/workspaces/useScopedResource";
import { useWorkspaceOperation } from "../pages/workspaces/useWorkspaceOperation";
import { buildFolderTree, folderNameError } from "./folder-tree";
type Action = "create" | "rename" | "move" | "delete";
export function FolderBrowser({
  workspace,
  signal,
  canEdit,
  selected,
  onSelect,
  revisionKey = 0,
  onChanged,
}: {
  workspace: string;
  signal: AbortSignal;
  canEdit: boolean;
  selected: string | null;
  onSelect: (value: string | null) => void;
  revisionKey?: number;
  onChanged?: () => void;
}) {
  const [revision, setRevision] = useState(0);
  const resource = useScopedResource(
    workspace,
    signal,
    revision + revisionKey,
    foldersApi.list,
  );
  useEffect(() => {
    const refresh = () => setRevision((value) => value + 1);
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, []);
  const [action, setAction] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const refresh = async () => {
    setRevision((v) => v + 1);
    onChanged?.();
  };
  const operation = useWorkspaceOperation(signal, refresh);
  const tree = buildFolderTree(resource.data?.items ?? []);
  const current = selected ? tree.byId.get(selected) : null;
  const select = (value: string | null) => {
    onSelect(value);
    setAction(null);
    setError("");
    operation.clearFeedback();
  };
  const controls: [Action, string, boolean][] = [
    ["create", "Создать папку", (current?.depth ?? 0) < 3],
    ["rename", "Переименовать папку", !!current],
    ["move", "Переместить папку", !!current],
    [
      "delete",
      "Удалить папку",
      !!current &&
        !current.document_count &&
        !tree.children.get(current.id)?.length,
    ],
  ];
  return (
    <section className="workspace-card" aria-label="Папки">
      <nav aria-label="Путь к папке">
        <button
          type="button"
          disabled={operation.busy}
          onClick={() => select(null)}
        >
          Верхний уровень
        </button>
        <button
          type="button"
          disabled={operation.busy}
          onClick={() => setRevision((value) => value + 1)}
        >
          Обновить папки
        </button>
        {tree.path(selected).map((folder) => (
          <button
            type="button"
            key={folder.id}
            disabled={operation.busy}
            onClick={() => select(folder.id)}
          >
            {folder.name}
          </button>
        ))}
      </nav>
      {resource.loading ? (
        <p role="status">Загружаем папки…</p>
      ) : resource.failure ? (
        <ApiProblem
          failure={resource.failure}
          fallback="Не удалось загрузить папки."
          onRetry={() => void refresh()}
        />
      ) : selected && !current ? (
        <p role="alert">Папка недоступна. Выберите корень.</p>
      ) : (
        <>
          <ul>
            {(tree.children.get(selected) ?? []).map((folder) => (
              <li key={folder.id}>
                <button
                  disabled={operation.busy}
                  onClick={() => select(folder.id)}
                >
                  {folder.name} · {folder.document_count}
                </button>
              </li>
            ))}
          </ul>
          {canEdit && (
            <div className="workspace-actions">
              {controls
                .filter(([, , visible]) => visible)
                .map(([key, title]) => (
                  <button
                    key={key}
                    type="button"
                    className="upload-cancel-button"
                    disabled={operation.busy}
                    onClick={() => {
                      setAction(key);
                      setError("");
                      operation.clearFeedback();
                    }}
                  >
                    {title}
                  </button>
                ))}
            </div>
          )}
        </>
      )}
      {canEdit &&
        action &&
        !resource.loading &&
        !resource.failure &&
        (!selected || current) && (
          <form
            key={action + selected}
            onSubmit={(event) => {
              event.preventDefault();
              const data = new FormData(event.currentTarget);
              const name = String(data.get("name") ?? "").trim();
              if (action === "create" || action === "rename") {
                const invalid = folderNameError(name);
                if (invalid) {
                  setError(invalid);
                  return;
                }
              }
              const parent_id = String(data.get("parent") ?? "") || null;
              setError("");
              void operation
                .run(async (requestSignal) => {
                  if (action === "create")
                    return foldersApi.create(
                      workspace,
                      { name, parent_id: selected },
                      requestSignal,
                    );
                  if (!current) throw new Error("Папка недоступна.");
                  if (action === "delete") {
                    await foldersApi.remove(
                      workspace,
                      current.id,
                      requestSignal,
                    );
                    if (!requestSignal.aborted) select(current.parent_id);
                    return;
                  }
                  return foldersApi.update(
                    workspace,
                    current.id,
                    action === "move"
                      ? { version: current.version, parent_id }
                      : { version: current.version, name },
                    requestSignal,
                  );
                }, "Папки обновлены.")
                .then((done) => {
                  if (done) setAction(null);
                });
            }}
          >
            {(action === "create" || action === "rename") && (
              <label>
                Название папки
                <input
                  key={selected}
                  name="name"
                  defaultValue={action === "rename" ? current?.name : ""}
                  autoFocus
                  required
                />
              </label>
            )}
            {action === "move" && current && (
              <label>
                Куда переместить
                <select name="parent" defaultValue={current.parent_id ?? ""}>
                  {tree.destinations(current).map((folder) => (
                    <option key={folder?.id ?? "root"} value={folder?.id ?? ""}>
                      {folder
                        ? tree
                            .path(folder.id)
                            .map((item) => item.name)
                            .join(" / ")
                        : "Верхний уровень"}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {action === "delete" && (
              <p>Удалить пустую папку «{current?.name}»?</p>
            )}
            {error && <p role="alert">{error}</p>}
            <button
              type="submit"
              className="upload-button"
              disabled={operation.busy}
            >
              Подтвердить
            </button>
            <button
              type="button"
              className="upload-cancel-button"
              disabled={operation.busy}
              onClick={() => setAction(null)}
            >
              Отмена
            </button>
          </form>
        )}
      <ApiProblem
        failure={operation.failure}
        fallback="Не удалось изменить папку."
      />
    </section>
  );
}
