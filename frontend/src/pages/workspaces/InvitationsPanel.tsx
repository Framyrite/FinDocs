import { useScopedResource } from "./useScopedResource";
import { useCallback, useEffect, useRef, useState } from "react";
import { useBeforeUnload, useBlocker } from "react-router-dom";
import { invitationsApi } from "../../api/invitations";
import { ApiProblem } from "../../components/ApiProblem";
import type { Invitation, Workspace } from "../../types/api-v1";
import { displayDate, roleLabels } from "./workspace-utils";
import { useWorkspaceOperation } from "./useWorkspaceOperation";
const noRefresh = async () => {};

export function InvitationsPanel({
  workspace,
  signal,
}: {
  workspace: Workspace;
  signal: AbortSignal;
}) {
  const [revision, setRevision] = useState(0);
  const [link, setLink] = useState("");
  const [copyMessage, setCopyMessage] = useState("");
  const [revoke, setRevoke] = useState<Invitation | null>(null);
  const issuing = useRef(false);
  const operation = useWorkspaceOperation(signal, noRefresh);
  const locked = !signal.aborted && (operation.busy || Boolean(link));
  const blocker = useBlocker(locked);
  useEffect(() => {
    if (blocker.state === "blocked") blocker.reset();
  }, [blocker]);
  useBeforeUnload(
    useCallback(
      (event) => {
        if (!issuing.current && !link) return;
        if (signal.aborted) return;
        event.preventDefault();
        event.returnValue = "";
      },
      [link, signal],
    ),
  );
  const resource = useScopedResource(
    workspace.id,
    signal,
    revision,
    invitationsApi.listInvitations,
    workspace.status === "active",
  );
  const items = resource.data?.items ?? [];
  const { loading, failure } = resource;
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(link);
      setCopyMessage("Ссылка скопирована.");
    } catch {
      setCopyMessage("Выделите ссылку и скопируйте вручную.");
    }
  }
  if (signal.aborted) return null;
  return (
    <section className="workspace-card" aria-labelledby="invitations-title">
      <h2 id="invitations-title">Приглашения</h2>
      {workspace.status === "active" ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (issuing.current || link) return;
            const data = new FormData(event.currentTarget);
            const role = data.get("role");
            const days = Number(data.get("days"));
            if (
              (role !== "viewer" && role !== "editor") ||
              !Number.isInteger(days) ||
              days < 1 ||
              days > 7
            )
              return;
            issuing.current = true;
            void operation
              .run(
                async (requestSignal) => {
                  const result = await invitationsApi.createInvitation(
                    workspace.id,
                    { role, expires_in_days: days },
                    requestSignal,
                  );
                  if (!requestSignal.aborted && !signal.aborted) {
                    setLink(result.invite_url);
                    setCopyMessage("");
                    setRevision((value) => value + 1);
                  }
                },
                "",
                false,
              )
              .finally(() => {
                issuing.current = false;
              });
          }}
        >
          <div className="workspace-actions">
            <label>
              Роль
              <select name="role" disabled={operation.busy || Boolean(link)}>
                <option value="viewer">Читатель</option>
                <option value="editor">Редактор</option>
              </select>
            </label>
            <label>
              Срок, дней
              <input
                name="days"
                type="number"
                min={1}
                max={7}
                step={1}
                defaultValue={7}
                required
                disabled={operation.busy || Boolean(link)}
              />
            </label>
            <button
              className="upload-button"
              disabled={
                operation.busy ||
                Boolean(link) ||
                loading ||
                Boolean(failure) ||
                items.length >= 50
              }
            >
              Создать приглашение
            </button>
          </div>
        </form>
      ) : (
        <p>
          В архиве нельзя создавать приглашения. Список активных приглашений
          доступен после разархивации.
        </p>
      )}
      {link && (
        <div className="workspace-invite-result">
          <p>Ссылка показывается один раз. Скопируйте её перед продолжением.</p>
          <label>
            Ссылка-приглашение
            <input
              readOnly
              value={link}
              onFocus={(event) => event.currentTarget.select()}
            />
          </label>
          <div className="workspace-actions">
            <button
              className="upload-cancel-button"
              onClick={() => void copyLink()}
            >
              Скопировать ссылку
            </button>
            <button className="upload-button" onClick={() => setLink("")}>
              Ссылка сохранена
            </button>
          </div>
          <p role="status">{copyMessage}</p>
        </div>
      )}
      <ApiProblem
        failure={revoke ? null : operation.failure}
        fallback="Не удалось изменить приглашение."
      />
      {operation.notice && <p role="status">{operation.notice}</p>}
      {loading ? (
        <p role="status">Загружаем приглашения…</p>
      ) : failure ? (
        <ApiProblem
          failure={failure}
          fallback="Не удалось загрузить приглашения."
          onRetry={() => setRevision((value) => value + 1)}
        />
      ) : workspace.status === "active" && items.length === 0 ? (
        <p>Активных приглашений нет.</p>
      ) : (
        <ul className="workspace-members">
          {items.map((item) => (
            <li key={item.id}>
              <span>
                {roleLabels[item.role]} · до {displayDate(item.expires_at)}
              </span>
              <button
                className="upload-cancel-button"
                disabled={operation.busy || Boolean(link)}
                onClick={() => setRevoke(item)}
              >
                Отозвать приглашение
              </button>
            </li>
          ))}
        </ul>
      )}
      {revoke && (
        <RevokeConfirmation
          failure={operation.failure}
          busy={operation.busy}
          onCancel={() => setRevoke(null)}
          onConfirm={() => {
            void operation
              .run(
                (requestSignal) =>
                  invitationsApi.revokeInvitation(
                    workspace.id,
                    revoke.id,
                    requestSignal,
                  ),
                "Приглашение отозвано.",
                false,
              )
              .then((done) => {
                if (done) {
                  setRevoke(null);
                  setRevision((value) => value + 1);
                }
              });
          }}
        />
      )}
    </section>
  );
}
function RevokeConfirmation({
  failure,
  busy,
  onCancel,
  onConfirm,
}: {
  failure: unknown;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="upload-dialog workspace-dialog"
      aria-labelledby="revoke-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <h2 id="revoke-title">Отозвать приглашение?</h2>
      <p>Ссылка перестанет действовать.</p>
      <ApiProblem failure={failure} fallback="Не удалось отозвать приглашение." />
      <div className="workspace-actions">
        <button
          className="upload-cancel-button"
          disabled={busy}
          onClick={onCancel}
        >
          Отмена
        </button>
        <button className="upload-button" disabled={busy} onClick={onConfirm}>
          Отозвать
        </button>
      </div>
    </dialog>
  );
}
