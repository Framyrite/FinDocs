import { RequestDiagnostics } from "../components/ApiProblem";
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "./auth-context";
import { getLoginReturnState } from "./auth-navigation";
import "./AuthGuards.css";

export function RequireAuth() {
  const { status, error, errorRequestId, refreshSession, sessionVersion } =
    useAuth();
  const location = useLocation();

  if (status === "checking") {
    return (
      <main className="auth-state" role="status">
        Проверяем сессию…
      </main>
    );
  }

  if (status === "error") {
    return (
      <main className="auth-state">
        <section className="auth-state-card">
          <h1>Не удалось открыть FinDocs</h1>
          <p role="alert">{error}</p>
          <RequestDiagnostics requestId={errorRequestId} />

          <button type="button" onClick={() => void refreshSession()}>
            Повторить
          </button>
        </section>
      </main>
    );
  }

  if (status === "anonymous") {
    // В историю передаём только разрешённый pathname, без query и fragment.
    return (
      <Navigate
        to="/login"
        replace
        state={getLoginReturnState(location.pathname)}
      />
    );
  }

  // При смене сессии приватные компоненты создаются заново, без старого state.
  return <Outlet key={sessionVersion} />;
}
