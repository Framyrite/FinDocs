import { useEffect, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../../auth/auth-context";
import {
  getLoginReturnState,
  getPersonalLibraryPath,
  getSafeReturnPath,
} from "../../auth/auth-navigation";
import type { RegisterRequest } from "../../types/api-v1";
import { AuthLayout } from "./AuthLayout";
import { AuthEntry } from "./AuthEntry";
import type { AuthMode } from "./AuthEntry";
import { RecoveryCode } from "./RecoveryCode";

type Step =
  { kind: "form" } | { kind: "recovery"; code: string } | { kind: "expired" };

function readReturnTo(state: unknown): unknown {
  return typeof state === "object" && state !== null && "returnTo" in state
    ? state.returnTo
    : undefined;
}

// Одна страница используется маршрутами /login и /register.
export function AuthPage({ mode }: { mode: AuthMode }) {
  const {
    status,
    session,
    error,
    sessionSignal,
    login,
    register,
    refreshSession,
    cancelPendingAction,
  } = useAuth();

  const navigate = useNavigate();
  const location = useLocation();

  const [step, setStep] = useState<Step>({ kind: "form" });
  const [registering, setRegistering] = useState(false);
  const alive = useRef(false);

  useEffect(() => {
    alive.current = true;

    return () => {
      alive.current = false;
    };
  }, []);

  // Cleanup срабатывает и при уходе, и при смене /login на /register через историю.
  useEffect(() => cancelPendingAction, [cancelPendingAction, mode]);

  // Потеря или смена сессии удаляет ещё не подтверждённый код из состояния.
  useEffect(() => {
    const forgetCode = () =>
      setStep((previous) =>
        previous.kind === "recovery" ? { kind: "expired" } : previous,
      );

    sessionSignal.addEventListener("abort", forgetCode);

    return () => sessionSignal.removeEventListener("abort", forgetCode);
  }, [sessionSignal]);

  async function handleRegister(data: RegisterRequest) {
    setStep({ kind: "form" });
    setRegistering(true);

    try {
      const code = await register(data);
      if (alive.current) setStep({ kind: "recovery", code });
    } finally {
      if (alive.current) setRegistering(false);
    }
  }

  function switchMode(next: AuthMode) {
    const returnTo = readReturnTo(location.state);
    const state =
      typeof returnTo === "string" ? getLoginReturnState(returnTo) : undefined;

    setStep({ kind: "form" });
    navigate(next === "login" ? "/login" : "/register", { state });
  }

  if (
    step.kind === "recovery" &&
    mode === "register" &&
    status === "authenticated" &&
    session
  ) {
    const libraryPath = getPersonalLibraryPath(session.personal_workspace_id);

    return (
      <AuthLayout>
        <RecoveryCode
          code={step.code}
          onConfirm={() => {
            // Удаляем код, затем заменяем страницу регистрации личной библиотекой.
            setStep({ kind: "form" });
            navigate(libraryPath, { replace: true });
          }}
        />
      </AuthLayout>
    );
  }

  // Во время регистрации смена статуса на authenticated не скрывает форму
  // до получения recovery_code. После этого первым сработает блок выше.
  if (status === "authenticated" && session && !registering) {
    const target =
      mode === "login"
        ? getSafeReturnPath(
            readReturnTo(location.state),
            session.personal_workspace_id,
          )
        : getPersonalLibraryPath(session.personal_workspace_id);

    return <Navigate to={target} replace />;
  }

  if (step.kind === "expired" && mode === "register")
    return <Navigate to="/login" replace />;

  if (status === "checking") {
    return (
      <AuthLayout>
        <div className="fd-auth-result">
          <h2>Проверяем сессию</h2>
          <p role="status">Подождите немного…</p>
        </div>
      </AuthLayout>
    );
  }

  if (status === "error") {
    return (
      <AuthLayout>
        <div className="fd-auth-result">
          <h2>Не удалось проверить сессию</h2>

          <p role="alert" className="fd-auth-field-feedback--error">
            {error}
          </p>

          <button
            type="button"
            className="fd-auth-submit"
            onClick={() => void refreshSession()}
          >
            Повторить
          </button>
        </div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <AuthEntry
        mode={mode}
        onModeChange={switchMode}
        onLogin={login}
        onRegister={handleRegister}
      />
    </AuthLayout>
  );
}
