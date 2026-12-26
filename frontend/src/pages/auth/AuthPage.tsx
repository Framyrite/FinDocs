import { RequestDiagnostics } from "../../components/ApiProblem";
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
  | { kind: "form" }
  | { kind: "recovery"; code: string; ownerSignal: AbortSignal }
  | { kind: "expired" };

function readReturnTo(state: unknown): unknown {
  return typeof state === "object" && state !== null && "returnTo" in state
    ? state.returnTo
    : undefined;
}

// Одна страница используется маршрутами /login и /register.
export function AuthPage({ mode }: { mode: AuthMode }) {
  const {
    status,
    sessionEnded,
    session,
    error,
    errorRequestId,
    getIdentitySignal,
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

  // Отмена приватных запросов при auth/me не означает потерю владельца кода.
  useEffect(() => {
    if (step.kind !== "recovery") return;

    const { ownerSignal } = step;
    const forgetCode = () =>
      setStep((previous) =>
        previous.kind === "recovery" && previous.ownerSignal === ownerSignal
          ? { kind: "expired" }
          : previous,
      );

    if (ownerSignal.aborted) {
      forgetCode();
      return;
    }

    ownerSignal.addEventListener("abort", forgetCode);
    return () => ownerSignal.removeEventListener("abort", forgetCode);
  }, [step]);

  async function handleRegister(data: RegisterRequest) {
    setStep({ kind: "form" });
    setRegistering(true);

    try {
      const code = await register(data);

      if (alive.current) {
        setStep({
          kind: "recovery",
          code,
          ownerSignal: getIdentitySignal(),
        });
      }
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

  const sessionFeedback =
    status === "checking" ? (
      <div className="fd-auth-result">
        <h2>Проверяем сессию</h2>
        <p role="status">Подождите немного…</p>
      </div>
    ) : status === "error" ? (
      <div className="fd-auth-result">
        <h2>Не удалось проверить сессию</h2>

        <p role="alert" className="fd-auth-field-feedback--error">
          {error}
        </p>
        <RequestDiagnostics requestId={errorRequestId} />

        <button
          type="button"
          className="fd-auth-submit"
          onClick={() => void refreshSession()}
        >
          Повторить
        </button>
      </div>
    ) : null;

  if (
    step.kind === "recovery" &&
    mode === "register" &&
    !step.ownerSignal.aborted
  ) {
    return (
      <AuthLayout>
        <RecoveryCode
          code={step.code}
          concealed={status !== "authenticated" || !session}
          onConfirm={() => {
            if (
              !session ||
              status !== "authenticated" ||
              step.ownerSignal.aborted
            )
              return;

            const libraryPath = getPersonalLibraryPath(
              session.personal_workspace_id,
            );

            setStep({ kind: "form" });
            navigate(
              readReturnTo(location.state) === "/invite"
                ? "/invite"
                : libraryPath,
              { replace: true },
            );
          }}
        />

        {sessionFeedback}
      </AuthLayout>
    );
  }

  // Во время регистрации смена статуса на authenticated не скрывает форму
  // до получения recovery_code. После этого первым сработает блок выше.
  if (status === "authenticated" && session && !registering) {
    const target =
      mode === "login" || readReturnTo(location.state) === "/invite"
        ? getSafeReturnPath(
            readReturnTo(location.state),
            session.personal_workspace_id,
          )
        : getPersonalLibraryPath(session.personal_workspace_id);

    return <Navigate to={target} replace />;
  }

  if (step.kind === "expired" && mode === "register")
    return <Navigate to="/login" replace />;

  if (sessionFeedback) return <AuthLayout>{sessionFeedback}</AuthLayout>;

  return (
    <AuthLayout>
      {sessionEnded && (
        <p role="status" className="fd-auth-session-ended">
          Сессия истекла или была завершена. Войдите снова.
        </p>
      )}
      <AuthEntry
        mode={mode}
        onModeChange={switchMode}
        onLogin={login}
        onRegister={handleRegister}
      />
    </AuthLayout>
  );
}
