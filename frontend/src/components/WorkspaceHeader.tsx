import { useContext } from "react";
import { WorkspaceContext } from "../workspaces/workspace-context";
import { WorkspaceSwitcher } from "../workspaces/WorkspaceSwitcher";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { getApiErrorMessage } from "../api/errors";
import { useAuth } from "../auth/auth-context";
import { getPersonalLibraryPath } from "../auth/auth-navigation";
import brandMark from "../assets/logo.png";
import { Icon } from "./Icon";
import "./workspace-header.css";

export function WorkspaceHeader({
  workspaceId,
  sessionSignal,
  tab,
  canRead,
}: {
  workspaceId: string;
  sessionSignal: AbortSignal;
  tab: "library" | "chats" | "account" | "workspaces";
  canRead: boolean;
  canWrite: boolean;
}) {
  const { logout, isSubmitting } = useAuth();
  const navigate = useNavigate();
  const view = useContext(WorkspaceContext);
  const [error, setError] = useState("");

  async function signOut() {
    setError("");

    try {
      await logout();
    } catch (failure) {
      if (!sessionSignal.aborted)
        setError(
          getApiErrorMessage(failure, "Не удалось выйти. Попробуйте снова."),
        );
    }
  }

  return (
    <header className="app-header workspace-header">
      <button
        type="button"
        className="brand"
        onClick={() => navigate(getPersonalLibraryPath(workspaceId))}
        aria-label="FinDocs — библиотека"
      >
        <img className="brand-symbol" src={brandMark} alt="" />
        <span className="brand-copy">
          <span className="brand-wordmark">
            <span className="brand-fin">Fin</span>
            <span className="brand-docs">Docs</span>
          </span>
        </span>
      </button>

      <div className="workspace-slot">
        <WorkspaceSwitcher />
      </div>

      <nav className="main-nav" aria-label="Основная навигация">
        <button
          type="button"
          className={`nav-tab ${tab === "library" ? "nav-tab--active" : ""}`}
          aria-current={tab === "library" ? "page" : undefined}
          onClick={() => navigate(getPersonalLibraryPath(workspaceId))}
        >
          <Icon name="files" size={18} />{" "}
          {view?.workspace?.kind === "shared" ? "Документы" : "Мои документы"}
        </button>

        <button
          type="button"
          className={`nav-tab ${tab === "chats" ? "nav-tab--active" : ""}`}
          aria-current={tab === "chats" ? "page" : undefined}
          disabled={!canRead || sessionSignal.aborted}
          onClick={() =>
            navigate(`/w/${encodeURIComponent(workspaceId)}/chats`)
          }
        >
          <Icon name="message-dots" size={18} /> Чаты
        </button>
        <button
          type="button"
          onClick={() =>
            navigate(`/w/${encodeURIComponent(workspaceId)}/settings`)
          }
          className={`nav-tab ${tab === "workspaces" ? "nav-tab--active" : ""}`}
          aria-current={tab === "workspaces" ? "page" : undefined}
        >
          Пространство
        </button>
        <button
          type="button"
          onClick={() => navigate("/account")}
          className={`nav-tab ${tab === "account" ? "nav-tab--active" : ""}`}
          aria-current={tab === "account" ? "page" : undefined}
        >
          Аккаунт
        </button>
      </nav>

      <button
        type="button"
        className="upload-cancel-button library-signout"
        disabled={isSubmitting}
        onClick={() => void signOut()}
      >
        {isSubmitting ? "Выходим…" : "Выйти"}
      </button>

      {error && !sessionSignal.aborted && (
        <p role="alert" className="workspace-header-error">
          {error}
        </p>
      )}
    </header>
  );
}
