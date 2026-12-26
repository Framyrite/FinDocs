import { useEffect, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../../auth/auth-context";
import { invitationsApi } from "../../api/invitations";
import { ApiRequestError } from "../../api/errors";
import { ApiProblem } from "../../components/ApiProblem";
import { AuthLayout } from "../auth/AuthLayout";
import { getPersonalLibraryPath } from "../../auth/auth-navigation";
import {
  clearPendingInvitation,
  isInvitationToken,
  onInvitationCleared,
  readPendingInvitation,
  rememberPendingInvitation,
} from "../../workspaces/pending-invitation";
import { displayDate, roleLabels } from "./workspace-utils";
import { useScopedResource } from "./useScopedResource";
import { useWorkspaceOperation } from "./useWorkspaceOperation";

function initialToken() {
  const hash = window.location.hash;
  if (!hash) return readPendingInvitation();
  const values = new URLSearchParams(hash.slice(1)).getAll("token");
  return values.length === 1 && isInvitationToken(values[0]) ? values[0] : "";
}
const loadInvitation = (token: string, signal: AbortSignal) =>
  invitationsApi.lookupInvitation({ token }, signal).catch((error) => {
    if (
      !signal.aborted &&
      error instanceof ApiRequestError &&
      error.status === 404
    )
      clearPendingInvitation();
    throw error;
  });
const noRefresh = async () => {};
export function InvitePage() {
  const auth = useAuth();
  const navigate = useNavigate();
  const [token, setToken] = useState(initialToken);
  const [revision, setRevision] = useState(0);
  const resource = useScopedResource(
    token,
    auth.sessionSignal,
    revision,
    loadInvitation,
    auth.status === "authenticated" && Boolean(token),
  );
  const operation = useWorkspaceOperation(auth.sessionSignal, noRefresh);
  useEffect(() => onInvitationCleared(() => setToken("")), []);
  useEffect(() => {
    // Не оставляем fragment в истории, не переносим токен в query или API URL.
    if (window.location.hash)
      window.history.replaceState(
        window.history.state,
        "",
        window.location.pathname + window.location.search,
      );
    if (!token) clearPendingInvitation();
    else if (auth.status === "anonymous") rememberPendingInvitation(token);
  }, [token, auth.status]);
  if (auth.status === "checking")
    return (
      <AuthLayout>
        <p role="status">Проверяем сессию…</p>
      </AuthLayout>
    );
  if (auth.status === "error")
    return (
      <AuthLayout>
        <p role="alert">{auth.error}</p>
        <button
          className="fd-auth-submit"
          onClick={() => void auth.refreshSession()}
        >
          Повторить проверку
        </button>
      </AuthLayout>
    );
  if (!token)
    return (
      <AuthLayout>
        <section className="fd-auth-result">
          <h2>Приглашение недействительно</h2>
          <p>
            Ссылка отсутствует, истекла, была использована или отозвана.
            Попросите владельца создать новое приглашение.
          </p>
          <button
            className="fd-auth-submit"
            onClick={() =>
              navigate(
                auth.session
                  ? getPersonalLibraryPath(auth.session.personal_workspace_id)
                  : "/login",
                { replace: true },
              )
            }
          >
            Продолжить
          </button>
        </section>
      </AuthLayout>
    );
  if (auth.status === "anonymous")
    return <Navigate to="/login" replace state={{ returnTo: "/invite" }} />;
  const preview = resource.data;
  const failure = operation.failure || resource.failure;
  const retry = () => {
    operation.clearFeedback();
    setRevision((value) => value + 1);
  };
  return (
    <AuthLayout>
      <section className="fd-auth-result">
        <h2>Приглашение в пространство</h2>
        {resource.loading ? (
          <p role="status">Проверяем приглашение…</p>
        ) : (
          preview && (
            <>
              <p>«{preview.workspace_name}»</p>
              <p>
                Ваша роль: {roleLabels[preview.role]} · Срок:{" "}
                {displayDate(preview.expires_at)}
              </p>
              <p>
                Документы доступны участникам. Ваши чаты остаются приватными.
              </p>
            </>
          )
        )}
        {failure instanceof ApiRequestError &&
        failure.code === "already_member" ? (
          <p role="alert">
            Вы уже участник этого пространства. Откройте его через переключатель
            пространств.
          </p>
        ) : failure instanceof ApiRequestError &&
          failure.code === "member_limit_reached" ? (
          <p role="alert">
            В пространстве достигнут лимит участников. Обратитесь к владельцу.
          </p>
        ) : (
          <ApiProblem
            failure={failure}
            fallback="Не удалось проверить приглашение."
            onRetry={!preview && !resource.loading ? retry : undefined}
          />
        )}
        <button
          className="fd-auth-submit"
          disabled={
            resource.loading ||
            operation.busy ||
            !preview ||
            (failure instanceof ApiRequestError &&
              [409, 429].includes(failure.status))
          }
          onClick={() => {
            void operation.run(
              async (signal) => {
                try {
                  const workspace = await invitationsApi.acceptInvitation(
                    { token },
                    signal,
                  );
                  if (signal.aborted) return;
                  clearPendingInvitation();
                  navigate(getPersonalLibraryPath(workspace.id), {
                    replace: true,
                  });
                } catch (error) {
                  if (
                    !signal.aborted &&
                    error instanceof ApiRequestError &&
                    error.status === 404
                  )
                    clearPendingInvitation();
                  throw error;
                }
              },
              "",
              false,
            );
          }}
        >
          {operation.busy ? "Принимаем…" : "Принять приглашение"}
        </button>
        {preview &&
          failure instanceof ApiRequestError &&
          failure.status === 429 && (
            <button className="fd-auth-secondary" onClick={retry}>
              Проверить ещё раз
            </button>
          )}
        <button
          className="fd-auth-secondary"
          disabled={operation.busy}
          onClick={() => {
            clearPendingInvitation();
            if (auth.session)
              navigate(
                getPersonalLibraryPath(auth.session.personal_workspace_id),
                { replace: true },
              );
          }}
        >
          Отмена
        </button>
      </section>
    </AuthLayout>
  );
}
