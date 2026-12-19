import { Navigate, Outlet, useLocation, useParams } from "react-router-dom";
import { useAuth } from "../auth/auth-context";
import { getPersonalLibraryPath } from "../auth/auth-navigation";
import { useWorkspace } from "../hooks/useWorkspace";
import { WorkspaceHeader } from "../components/WorkspaceHeader";
import { WorkspaceContext } from "./workspace-context";

export function RequireWorkspace() {
  const { session, sessionSignal, sessionVersion } = useAuth();
  const { workspaceId } = useParams();
  if (!session || !workspaceId || sessionSignal.aborted) return null;
  return (
    <WorkspaceScope
      key={`${sessionVersion}:${workspaceId}`}
      workspaceId={workspaceId}
    />
  );
}

function WorkspaceScope({ workspaceId }: { workspaceId: string }) {
  const { sessionSignal } = useAuth();
  const view = useWorkspace(workspaceId, sessionSignal);
  const location = useLocation();
  const settings = location.pathname === `/w/${workspaceId}/settings`;
  if (view.fallbackId)
    return <Navigate to={getPersonalLibraryPath(view.fallbackId)} replace />;
  return (
    <WorkspaceContext value={view}>
      {(view.canRead || (settings && view.workspace)) && view.contentSignal ? (
        <Outlet key={view.contentVersion} />
      ) : (
        <div className="app-shell">
          <WorkspaceHeader
            workspaceId={workspaceId}
            sessionSignal={sessionSignal}
            tab="library"
            canRead={false}
            canWrite={false}
          />
          <main className="app-workspace">
            {view.isLoading ? (
              <p role="status">Открываем пространство…</p>
            ) : (
              <section className="auth-state-card">
                <h1>
                  {view.workspace?.status === "pending_deletion"
                    ? "Пространство ожидает удаления"
                    : "Пространство недоступно"}
                </h1>
                <p role="alert">
                  {view.workspace?.delete_after
                    ? `Содержимое недоступно. Удаление запланировано на ${new Date(view.workspace.delete_after).toLocaleString("ru-RU")}.`
                    : view.error ||
                      "Выберите доступное пространство или повторите загрузку."}
                </p>
                {view.workspace?.status === "pending_deletion" && (
                  <Navigate to={`/w/${workspaceId}/settings`} replace />
                )}
                <button
                  type="button"
                  className="upload-cancel-button"
                  onClick={view.reload}
                >
                  Повторить
                </button>
              </section>
            )}
          </main>
        </div>
      )}
    </WorkspaceContext>
  );
}
