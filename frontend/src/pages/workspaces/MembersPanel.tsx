import { useScopedResource } from "./useScopedResource";
import { useEffect, useRef, useState } from "react";
import { membersApi } from "../../api/members";
import { workspacesApi } from "../../api/workspaces";
import { ApiProblem } from "../../components/ApiProblem";
import type { Member, Workspace } from "../../types/api-v1";
import { useWorkspaceOperation } from "./useWorkspaceOperation";
import { roleLabels } from "./workspace-utils";

export function MembersPanel({
  workspace,
  signal,
  refresh,
}: {
  workspace: Workspace;
  signal: AbortSignal;
  refresh: () => Promise<void>;
}) {
  const [revision, setRevision] = useState(0);
  const [target, setTarget] = useState<Member | "transfer" | null>(null);
  const operation = useWorkspaceOperation(signal, refresh);
  const resource = useScopedResource(
    workspace.id,
    signal,
    revision,
    membersApi.listMembers,
  );
  const members = resource.data?.items ?? [];
  const { loading, failure } = resource;
  const owner = workspace.my_role === "owner";
  const candidates = members.filter(
    (member) => !member.user.deleted && member.role !== "owner",
  );
  return (
    <section className="workspace-card" aria-labelledby="members-title">
      <h2 id="members-title">Участники</h2>
      {loading ? (
        <p role="status">Загружаем участников…</p>
      ) : failure ? (
        <ApiProblem
          failure={failure}
          fallback="Не удалось загрузить участников."
          onRetry={() => setRevision((value) => value + 1)}
        />
      ) : members.length === 0 ? (
        <p>Участники не найдены.</p>
      ) : (
        <ul className="workspace-members">
          {members.map((member) => (
            <li key={member.user.id}>
              <span className="workspace-member-name">
                <strong>
                  {member.user.deleted
                    ? "Удалённый пользователь"
                    : member.user.display_name}
                </strong>
                {!member.user.deleted && <small>{member.email}</small>}
              </span>
              {owner && member.role !== "owner" && !member.user.deleted ? (
                <>
                  <label>
                    <span className="visually-hidden">
                      Роль: {member.user.display_name}
                    </span>
                    <select
                      aria-label={`Роль: ${member.user.display_name}`}
                      value={member.role}
                      disabled={operation.busy}
                      onChange={(event) => {
                        const role = event.target.value;
                        if (role !== "editor" && role !== "viewer") return;
                        void operation
                          .run((requestSignal) =>
                            membersApi.changeMemberRole(
                              workspace.id,
                              member.user.id,
                              { role },
                              requestSignal,
                            ),
                          )
                          .then((done) => {
                            if (done) setRevision((value) => value + 1);
                          });
                      }}
                    >
                      <option value="viewer">Читатель</option>
                      <option value="editor">Редактор</option>
                    </select>
                  </label>
                  <button
                    className="upload-cancel-button"
                    disabled={operation.busy}
                    onClick={() => setTarget(member)}
                  >
                    Исключить{" "}
                    <span className="visually-hidden">
                      {member.user.display_name}
                    </span>
                  </button>
                </>
              ) : (
                <span>{roleLabels[member.role]}</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {owner && !loading && !failure && (
        <button
          className="upload-cancel-button"
          disabled={operation.busy || candidates.length === 0}
          onClick={() => setTarget("transfer")}
        >
          Передать владение
        </button>
      )}
      {!target && (
        <ApiProblem
          failure={operation.failure}
          fallback="Не удалось изменить участника."
        />
      )}
      {operation.notice && <p role="status">{operation.notice}</p>}
      {target && (
        <MemberConfirmation
          target={target}
          candidates={candidates}
          busy={operation.busy}
          failure={operation.failure}
          onCancel={() => setTarget(null)}
          onSubmit={async (form) => {
            const data = new FormData(form);
            const password = String(data.get("password") ?? "");
            const newOwner = String(data.get("new_owner_id") ?? "");
            if (
              target === "transfer" &&
              (!password ||
                !candidates.some((member) => member.user.id === newOwner))
            )
              return;
            try {
              const done = await operation.run((requestSignal) =>
                target === "transfer"
                  ? workspacesApi.transferOwnership(
                      workspace.id,
                      {
                        version: workspace.version,
                        new_owner_id: newOwner,
                        password,
                      },
                      requestSignal,
                    )
                  : membersApi.removeMember(
                      workspace.id,
                      target.user.id,
                      requestSignal,
                    ),
              );
              if (done) {
                setTarget(null);
                setRevision((value) => value + 1);
              }
            } finally {
              // Поддерживаем автозаполнение: читаем DOM при submit и очищаем пароль после запроса.
              const input = form.elements.namedItem("password");
              if (input instanceof HTMLInputElement) input.value = "";
            }
          }}
        />
      )}
    </section>
  );
}
function MemberConfirmation({
  target,
  candidates,
  busy,
  failure,
  onCancel,
  onSubmit,
}: {
  target: Member | "transfer";
  candidates: Member[];
  busy: boolean;
  failure: unknown;
  onCancel: () => void;
  onSubmit: (form: HTMLFormElement) => Promise<void>;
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
      aria-labelledby="member-confirm-title"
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
        <h2 id="member-confirm-title">
          {target === "transfer"
            ? "Передать владение?"
            : "Исключить участника?"}
        </h2>
        {target === "transfer" ? (
          <>
            <p>
              Вы станете редактором. Новый владелец сможет управлять участниками
              и удалить пространство.
            </p>
            <label>
              Новый владелец
              <select name="new_owner_id" disabled={busy}>
                {candidates.map((member) => (
                  <option key={member.user.id} value={member.user.id}>
                    {member.user.display_name} — {member.email}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Текущий пароль
              <input
                name="password"
                type="password"
                autoComplete="current-password"
                required
                maxLength={128}
                disabled={busy}
              />
            </label>
          </>
        ) : (
          <p>
            «{target.user.display_name}» потеряет доступ. Его приватные чаты в
            этом пространстве будут удалены и не восстановятся при повторном
            вступлении.
          </p>
        )}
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
