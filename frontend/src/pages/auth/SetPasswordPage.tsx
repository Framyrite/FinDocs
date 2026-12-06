import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ApiRequestError, getApiErrorMessage } from "../../api/errors";
import { useAuth } from "../../auth/auth-context";
import {
  clearResetTokenFromUrl,
  parseResetTokenFragment,
} from "../../auth/reset-token";
import { AuthLayout } from "./AuthLayout";
import { RecoveryCode } from "./RecoveryCode";

type Step =
  | { kind: "form"; token: string }
  | { kind: "invalid" }
  | { kind: "recovery"; code: string; ownerSignal: AbortSignal };

const passwordErrors: Record<string, string> = {
  too_short: "Пароль должен содержать не менее 15 символов.",
  too_long: "Пароль должен содержать не более 128 символов.",
  compromised: "Выберите менее распространённый пароль.",
  contains_personal_data: "Пароль не должен содержать имя или email.",
};

export function SetPasswordPage() {
  const {
    status,
    error: sessionError,
    refreshSession,
    getIdentitySignal,
    setPassword,
    cancelPendingAction,
  } = useAuth();
  const navigate = useNavigate();
  const id = useId();

  // Инициализатор только читает fragment: StrictMode может вызвать его дважды.
  const [step, setStep] = useState<Step>(() => {
    const token = parseResetTokenFragment(window.location.hash);
    return token ? { kind: "form", token } : { kind: "invalid" };
  });

  const [password, setValue] = useState("");
  const [visible, setVisible] = useState(false);
  const [fieldError, setFieldError] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [retryUntil, setRetryUntil] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  const remaining = Math.max(0, Math.ceil((retryUntil - now) / 1000));
  const busy = useRef(false);
  const alive = useRef(false);
  const input = useRef<HTMLInputElement>(null);

  // Убираем секрет из адреса до отрисовки. Он остаётся только в памяти страницы.
  useLayoutEffect(() => clearResetTokenFromUrl(), []);

  useEffect(() => {
    alive.current = true;

    return () => {
      alive.current = false;
      cancelPendingAction();
    };
  }, [cancelPendingAction]);

  // После сброса обычное отсутствие сессии ожидаемо. Новый пользователь
  // или подтверждённая смена владельца удаляет код из памяти этой формы.
  useEffect(() => {
    if (step.kind !== "recovery") return;

    const { ownerSignal } = step;
    const forgetCode = () =>
      setStep((previous) =>
        previous.kind === "recovery" && previous.ownerSignal === ownerSignal
          ? { kind: "invalid" }
          : previous,
      );

    if (ownerSignal.aborted) {
      forgetCode();
      return;
    }

    ownerSignal.addEventListener("abort", forgetCode);
    return () => ownerSignal.removeEventListener("abort", forgetCode);
  }, [step]);

  // Отсчитываем реальное время ожидания, указанное сервером в Retry-After.
  useEffect(() => {
    if (retryUntil <= Date.now()) return;

    const timer = window.setInterval(() => {
      const current = Date.now();
      setNow(current);

      if (current >= retryUntil) window.clearInterval(timer);
    }, 250);

    return () => window.clearInterval(timer);
  }, [retryUntil]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (busy.current || remaining > 0 || step.kind !== "form") return;

    // Менеджер паролей может изменить DOM без события onChange.
    const currentPassword = input.current?.value ?? password;
    setValue(currentPassword);

    const length = Array.from(currentPassword).length;
    const message =
      length < 15
        ? passwordErrors.too_short
        : length > 128
          ? passwordErrors.too_long
          : "";

    setFieldError(message);
    setError("");

    if (message) {
      input.current?.focus();
      return;
    }

    busy.current = true;
    setSubmitting(true);

    try {
      const code = await setPassword({
        token: step.token,
        new_password: currentPassword,
      });

      if (!alive.current) return;

      setValue("");

      // Замена шага удаляет использованный токен из состояния страницы.
      setStep({
        kind: "recovery",
        code,
        ownerSignal: getIdentitySignal(),
      });
    } catch (failure) {
      if (
        !alive.current ||
        (failure instanceof Error && failure.name === "AbortError")
      )
        return;

      if (failure instanceof ApiRequestError) {
        if (failure.code === "invalid_or_expired_token") {
          setValue("");
          setStep({ kind: "invalid" });
          return;
        }

        if (failure.code === "weak_password") {
          const reason = failure.details?.reason;

          setFieldError(
            typeof reason === "string" && Object.hasOwn(passwordErrors, reason)
              ? passwordErrors[reason]
              : "Выберите другой пароль.",
          );
          return;
        }

        if (failure.status === 429) {
          const seconds = failure.retryAfterSeconds;

          if (seconds !== undefined && seconds > 0) {
            const current = Date.now();
            setNow(current);
            setRetryUntil(current + seconds * 1000);
          }

          setError("Слишком много попыток. Попробуйте позже.");
          return;
        }
      }

      setError(
        failure instanceof ApiRequestError
          ? "Не удалось изменить пароль. Попробуйте ещё раз."
          : getApiErrorMessage(
              failure,
              "Не удалось изменить пароль. Попробуйте ещё раз.",
            ),
      );
    } finally {
      busy.current = false;
      if (alive.current) setSubmitting(false);
    }
  }

  if (step.kind === "recovery" && !step.ownerSignal.aborted) {
    return (
      <AuthLayout>
        <RecoveryCode
          code={step.code}
          concealed={status === "checking" || status === "error"}
          onConfirm={() => {
            if (
              step.ownerSignal.aborted ||
              status === "checking" ||
              status === "error"
            )
              return;

            setStep({ kind: "invalid" });

            // После сброса пароля все сессии отозваны: требуется новый вход.
            navigate("/login", { replace: true });
          }}
        />

        {status === "checking" && (
          <div className="fd-auth-result">
            <h2>Проверяем сессию</h2>
            <p role="status">Подождите немного…</p>
          </div>
        )}

        {status === "error" && (
          <div className="fd-auth-result">
            <h2>Не удалось проверить сессию</h2>
            <p role="alert">{sessionError}</p>

            <button
              type="button"
              className="fd-auth-submit"
              onClick={() => void refreshSession()}
            >
              Повторить
            </button>
          </div>
        )}
      </AuthLayout>
    );
  }

  if (step.kind === "invalid" || step.kind === "recovery") {
    return (
      <AuthLayout>
        <section className="fd-auth-result" aria-labelledby={`${id}-invalid`}>
          <h2 id={`${id}-invalid`}>Ссылка недействительна</h2>

          <p>
            Ссылка отсутствует, истекла или уже использована. Обратитесь к
            администратору за новой ссылкой восстановления.
          </p>

          <button
            type="button"
            className="fd-auth-submit"
            onClick={() => navigate("/login", { replace: true })}
          >
            Перейти ко входу
          </button>
        </section>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <header className="fd-auth-heading">
        <h2>Новый пароль</h2>
        <p>После изменения пароля потребуется войти в аккаунт заново.</p>
      </header>

      <form
        className="fd-auth-form"
        aria-label="Установка нового пароля"
        aria-busy={submitting}
        onSubmit={submit}
        noValidate
      >
        <fieldset className="fd-auth-fields" disabled={submitting}>
          <legend className="fd-auth-sr-only">Новый пароль аккаунта</legend>

          <div className="fd-auth-field">
            <label htmlFor={`${id}-password`}>Новый пароль</label>

            <div
              className={`fd-auth-input${fieldError ? " fd-auth-input--invalid" : ""}`}
            >
              <input
                ref={input}
                id={`${id}-password`}
                name="new_password"
                type={visible ? "text" : "password"}
                value={password}
                onChange={(event) => {
                  setValue(event.target.value);
                  setFieldError("");
                }}
                autoComplete="new-password"
                autoCapitalize="none"
                spellCheck={false}
                required
                aria-invalid={Boolean(fieldError)}
                aria-describedby={`${id}-feedback`}
              />

              <button
                type="button"
                className="fd-auth-password-toggle"
                aria-label={visible ? "Скрыть пароль" : "Показать пароль"}
                aria-pressed={visible}
                onClick={() => {
                  // Сохраняем автозаполнение перед перерисовкой поля.
                  setValue(input.current?.value ?? password);
                  setVisible(!visible);
                }}
              >
                {visible ? "Скрыть" : "Показать"}
              </button>
            </div>

            <p
              id={`${id}-feedback`}
              className={`fd-auth-field-feedback${fieldError ? " fd-auth-field-feedback--error" : ""}`}
            >
              {fieldError || "От 15 до 128 символов"}
            </p>
          </div>
        </fieldset>

        <div className="fd-auth-notice" aria-live="polite">
          {error && <p role="alert">{error}</p>}
        </div>

        <button
          type="submit"
          className="fd-auth-submit"
          disabled={submitting || remaining > 0}
        >
          {submitting
            ? "Сохраняем…"
            : remaining > 0
              ? `Повторить через ${remaining} с`
              : "Сохранить пароль"}
        </button>
      </form>
    </AuthLayout>
  );
}
