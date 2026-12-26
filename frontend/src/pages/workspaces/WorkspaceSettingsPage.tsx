import { useContext, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { WorkspaceContext } from "../../workspaces/workspace-context";
import { useAuth } from "../../auth/auth-context";
import { getPersonalLibraryPath } from "../../auth/auth-navigation";
import { workspacesApi } from "../../api/workspaces";
import { membersApi } from "../../api/members";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import { ApiProblem } from "../../components/ApiProblem";
import { formatFileSize } from "../../utils/format-file-size";
import type { Workspace } from "../../types/api-v1";
import { MembersPanel } from "./MembersPanel";
import { InvitationsPanel } from "./InvitationsPanel";
import { useWorkspaceOperation } from "./useWorkspaceOperation";
import {
  displayDate,
  roleLabels,
  stateLabels,
  workspaceNameError,
} from "./workspace-utils";
import "../../App.css";
import "./workspaces.css";

type Action =
  "rename" | "archive" | "unarchive" | "delete" | "restore" | "leave";
export function WorkspaceSettingsPage() {
  const view = useContext(WorkspaceContext);
  const { sessionSignal } = useAuth();
  if (!view?.workspace || !view.contentSignal || sessionSignal.aborted)
    return null;
  return (
    <Settings
      key={`${view.workspace.id}:${view.contentVersion}`}
      workspace={view.workspace}
      signal={view.contentSignal}
    />
  );
}
function Settings({
  workspace,
  signal,
}: {
  workspace: Workspace;
  signal: AbortSignal;
}) {
  const view = useContext(WorkspaceContext)!;
  const auth = useAuth();
  const navigate = useNavigate();
  const operation = useWorkspaceOperation(signal, view.refresh);
  const [action, setAction] = useState<Action | null>(null);
  const [validation, setValidation] = useState("");
  const owner = workspace.my_role === "owner";
  const shared = workspace.kind === "shared";
  const pending = workspace.status === "pending_deletion";
  const [deadlinePassed, setDeadlinePassed] = useState(
    () =>
      !workspace.delete_after ||
      Date.parse(workspace.delete_after) <= Date.now(),
  );
  useEffect(() => {
    if (!workspace.delete_after || deadlinePassed) return;
    const timer = window.setTimeout(
      () => setDeadlinePassed(true),
      Math.min(
        2147483647,
        Math.max(0, Date.parse(workspace.delete_after) - Date.now()),
      ),
    );
    return () => window.clearTimeout(timer);
  }, [workspace.delete_after, deadlinePassed]);
  const restoreAllowed = pending && owner && !deadlinePassed;
  async function submit(form: HTMLFormElement) {
    if (!action) return;
    setValidation("");
    const data = new FormData(form);
    const name = String(data.get("name") ?? "").trim();
    const confirmName = String(data.get("confirm_name") ?? "");
    if (action === "rename" && workspaceNameError(name)) {
      setValidation(workspaceNameError(name));
      return;
    }
    if (action === "delete" && confirmName !== workspace.name) {
      setValidation("Введите точное название пространства.");
      return;
    }
    const version = { version: workspace.version };
    const done = await operation.run(async (requestSignal) => {
      if (action === "rename")
        return workspacesApi.updateWorkspace(
          workspace.id,
          { ...version, name },
          requestSignal,
        );
      if (action === "archive")
        return workspacesApi.archiveWorkspace(
          workspace.id,
          version,
          requestSignal,
        );
      if (action === "unarchive")
        return workspacesApi.unarchiveWorkspace(
          workspace.id,
          version,
          requestSignal,
        );
      if (action === "delete")
        return workspacesApi.deleteWorkspace(
          workspace.id,
          { ...version, confirm_name: confirmName },
          requestSignal,
        );
      if (action === "restore")
        return workspacesApi.restoreWorkspace(
          workspace.id,
          version,
          requestSignal,
        );
      await membersApi.leaveWorkspace(workspace.id, requestSignal);
      if (!requestSignal.aborted && !signal.aborted) {
        view.reload();
        if (auth.session)
          navigate(getPersonalLibraryPath(auth.session.personal_workspace_id), {
            replace: true,
          });
      }
    });
    if (done) setAction(null);
  }
  const actions: { key: Action; label: string; visible: boolean }[] = [
    {
      key: "rename",
      label: "Переименовать",
      visible: shared && owner && workspace.status === "active",
    },
    {
      key: "archive",
      label: "Архивировать",
      visible: shared && owner && workspace.status === "active",
    },
    {
      key: "unarchive",
      label: "Разархивировать",
      visible: shared && owner && workspace.status === "archived",
    },
    {
      key: "delete",
      label: "Удалить пространство",
      visible: shared && owner && !pending,
    },
    {
      key: "restore",
      label: "Восстановить пространство",
      visible: shared && restoreAllowed,
    },
    {
      key: "leave",
      label: "Выйти из пространства",
      visible: shared && !owner && !pending,
    },
  ];
  return (
    <div className="app-shell">
      <WorkspaceHeader
        workspaceId={workspace.id}
        sessionSignal={auth.sessionSignal}
        tab="workspaces"
        canRead={view.canRead}
        canWrite={view.canEdit}
      />
      <main className="workspace-settings">
        <h1>Настройки пространства</h1>
        <section className="workspace-card">
          <h2>{workspace.name}</h2>
          <p>
            {shared ? "Общее пространство" : "Личное пространство"} ·{" "}
            {stateLabels[workspace.status]} · {roleLabels[workspace.my_role]}
          </p>
          <p>
            Участников: {workspace.member_count} · Документов:{" "}
            {workspace.usage.document_count} из {workspace.usage.document_limit}{" "}
            · Место: {formatFileSize(workspace.usage.storage_bytes)} из{" "}
            {formatFileSize(workspace.usage.storage_limit_bytes)}
          </p>
          {pending && (
            <p role="status">
              Содержимое недоступно. Удаление запланировано на{" "}
              {workspace.delete_after
                ? displayDate(workspace.delete_after)
                : "срок, указанный сервером"}
              .{" "}
              {restoreAllowed
                ? "До этого срока пространство можно восстановить."
                : "Срок восстановления истёк."}
            </p>
          )}
          {!shared && (
            <p>
              Личное пространство нельзя архивировать, передать или удалить
              отдельно от аккаунта.
            </p>
          )}
          {shared && owner && !pending && (
            <p>
              Чтобы выйти из пространства, сначала передайте владение другому
              участнику.
            </p>
          )}
          <div className="workspace-actions">
            {actions
              .filter((item) => item.visible)
              .map((item) => (
                <button
                  key={item.key}
                  className="upload-cancel-button"
                  disabled={operation.busy}
                  onClick={() => {
                    setValidation("");
                    setAction(item.key);
                  }}
                >
                  {item.label}
                </button>
              ))}
          </div>
          {!action && (
            <ApiProblem
              failure={operation.failure}
              fallback="Не удалось изменить пространство."
            />
          )}
          {operation.notice && <p role="status">{operation.notice}</p>}
          {view.refreshError && (
            <p role="alert">
              {view.refreshError}
              <button onClick={() => void view.refresh()}>
                Обновить данные
              </button>
            </p>
          )}
        </section>
        {shared && !pending && (
          <>
            <MembersPanel
              workspace={workspace}
              signal={signal}
              refresh={view.refresh}
            />
            {owner && (
              <InvitationsPanel workspace={workspace} signal={signal} />
            )}
          </>
        )}
        {action && (
          <WorkspaceConfirmation
            key={action}
            action={action}
            workspace={workspace}
            busy={operation.busy}
            failure={operation.failure}
            validation={validation}
            onCancel={() => setAction(null)}
            onSubmit={submit}
          />
        )}
      </main>
    </div>
  );
}
function WorkspaceConfirmation({
  action,
  workspace,
  busy,
  failure,
  validation,
  onCancel,
  onSubmit,
}: {
  action: Action;
  workspace: Workspace;
  busy: boolean;
  failure: unknown;
  validation: string;
  onCancel: () => void;
  onSubmit: (form: HTMLFormElement) => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  const title = {
    rename: "Переименовать пространство",
    archive: "Архивировать пространство?",
    unarchive: "Разархивировать пространство?",
    delete: "Удалить пространство?",
    restore: "Восстановить пространство?",
    leave: "Выйти из пространства?",
  }[action];
  return (
    <dialog
      ref={dialog}
      className="upload-dialog workspace-dialog"
      aria-labelledby="workspace-confirm-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void onSubmit(event.currentTarget);
        }}
      >
        <h2 id="workspace-confirm-title">{title}</h2>
        {action === "rename" && (
          <label>
            Название пространства
            <input
              name="name"
              defaultValue={workspace.name}
              disabled={busy}
              autoFocus
            />
          </label>
        )}
        {action === "archive" && (
          <p>
            Документы и чаты останутся доступны для чтения. Загрузка,
            редактирование и новые вопросы будут запрещены.
          </p>
        )}
        {action === "unarchive" && (
          <p>
            Участники снова смогут работать с документами согласно своим ролям.
          </p>
        )}
        {action === "delete" && (
          <>
            <p>
              Содержимое станет недоступным всем участникам. До срока
              окончательного удаления владелец сможет восстановить пространство.
            </p>
            <label>
              Введите точное название «{workspace.name}»
              <input name="confirm_name" disabled={busy} autoComplete="off" />
            </label>
          </>
        )}
        {action === "restore" && (
          <p>Восстановить доступ к пространству «{workspace.name}»?</p>
        )}
        {action === "leave" && (
          <p>
            Доступ к документам будет закрыт. Ваши чаты в этом пространстве
            будут удалены и не вернутся при повторном вступлении.
          </p>
        )}
        {validation && <p role="alert">{validation}</p>}
        <ApiProblem
          failure={failure}
          fallback="Не удалось выполнить действие."
        />
        <div className="workspace-actions">
          <button
            type="button"
            className="upload-cancel-button"
            disabled={busy}
            onClick={onCancel}
          >
            Отмена
          </button>
          <button className="upload-button" disabled={busy}>
            {busy ? "Выполняем…" : "Подтвердить"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
