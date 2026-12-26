import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../../auth/auth-context";
import { workspacesApi } from "../../api/workspaces";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import { ApiProblem } from "../../components/ApiProblem";
import { getPersonalLibraryPath } from "../../auth/auth-navigation";
import { useWorkspaceOperation } from "./useWorkspaceOperation";
import { workspaceNameError } from "./workspace-utils";
import "../../App.css";
import "./workspaces.css";
const noRefresh = async () => {};
export function CreateWorkspacePage() {
  const { session, sessionSignal } = useAuth();
  const navigate = useNavigate();
  const operation = useWorkspaceOperation(sessionSignal, noRefresh);
  const [validation, setValidation] = useState("");
  if (!session || sessionSignal.aborted) return null;
  return (
    <div className="app-shell">
      <WorkspaceHeader
        workspaceId={session.personal_workspace_id}
        sessionSignal={sessionSignal}
        tab="workspaces"
        canRead
        canWrite
      />
      <main className="workspace-settings">
        <h1>Создать общее пространство</h1>
        <section className="workspace-card">
          <p>
            Документы доступны участникам согласно их ролям. Чаты остаются
            личными.
          </p>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const name = String(
                new FormData(event.currentTarget).get("name") ?? "",
              ).trim();
              const error = workspaceNameError(name);
              setValidation(error);
              if (error) return;
              void operation.run(
                async (signal) => {
                  const created = await workspacesApi.createWorkspace(
                    { name },
                    signal,
                  );
                  if (!signal.aborted && !sessionSignal.aborted)
                    navigate(getPersonalLibraryPath(created.id));
                },
                "",
                false,
              );
            }}
          >
            <label>
              Название пространства
              <input name="name" autoFocus disabled={operation.busy} />
            </label>
            {validation && <p role="alert">{validation}</p>}
            <ApiProblem
              failure={operation.failure}
              fallback="Не удалось создать пространство."
            />
            <button className="upload-button" disabled={operation.busy}>
              {operation.busy ? "Создаём…" : "Создать пространство"}
            </button>
          </form>
        </section>
      </main>
    </div>
  );
}
