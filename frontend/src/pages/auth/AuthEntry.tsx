import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { LoginRequest, RegisterRequest } from "../../types/api-v1";
import { ApiRequestError, getApiErrorMessage } from "../../api/errors";
import { Icon } from "../../components/Icon";

export type AuthMode = "login" | "register";
type Field = "display_name" | "email" | "password";
type FieldErrors = Partial<Record<Field, string>>;

// Запросы и переходы задаёт страница. Форма управляет вводом и ошибками.
interface AuthEntryProps {
  mode: AuthMode;
  onModeChange: (mode: AuthMode) => void;
  onLogin: (data: LoginRequest) => Promise<void>;
  onRegister: (data: RegisterRequest) => Promise<void>;
}

const weakPasswordMessages: Record<string, string> = {
  too_short: "Пароль должен содержать не менее 15 символов.",
  too_long: "Пароль должен содержать не более 128 символов.",
  compromised: "Выберите менее распространённый пароль.",
  contains_personal_data: "Пароль не должен содержать имя или email.",
};

// Читаем DOM только в обработчиках: автозаполнение может не вызвать onChange.
function readFormValues(
  form: HTMLFormElement | null,
  fallback: { email: string; name: string; password: string },
) {
  function read(field: Field, value: string) {
    const element = form?.elements.namedItem(field);
    return element instanceof HTMLInputElement ? element.value : value;
  }

  return {
    email: read("email", fallback.email),
    name: read("display_name", fallback.name),
    password: read("password", fallback.password),
  };
}

interface AuthFieldProps {
  id: string;
  fieldName: Field;
  label: string;
  value: string;
  message?: string;
  register: boolean;
  showPassword: boolean;
  onChange: (field: Field) => void;
  onToggle: () => void;
}

// Отдельный компонент поля: чтение DOM остаётся в обработчиках родителя.
function AuthField({
  id,
  fieldName,
  label,
  value,
  message,
  register,
  showPassword,
  onChange,
  onToggle,
}: AuthFieldProps) {
  const isPassword = fieldName === "password";
  const feedbackId = `${id}-${fieldName}-feedback`;

  return (
    <div className="fd-auth-field">
      <label htmlFor={`${id}-${fieldName}`}>{label}</label>

      <div
        className={`fd-auth-input${message ? " fd-auth-input--invalid" : ""}`}
      >
        <input
          id={`${id}-${fieldName}`}
          name={fieldName}
          type={
            isPassword
              ? showPassword
                ? "text"
                : "password"
              : fieldName === "email"
                ? "email"
                : "text"
          }
          value={value}
          onChange={() => onChange(fieldName)}
          autoComplete={
            isPassword
              ? register
                ? "new-password"
                : "current-password"
              : fieldName === "email"
                ? "email"
                : "name"
          }
          autoCapitalize="none"
          spellCheck={false}
          required
          aria-invalid={Boolean(message)}
          aria-describedby={feedbackId}
        />

        {isPassword && (
          <button
            type="button"
            className="fd-auth-password-toggle"
            aria-label={showPassword ? "Скрыть пароль" : "Показать пароль"}
            aria-pressed={showPassword}
            onClick={onToggle}
          >
            {showPassword ? "Скрыть" : "Показать"}
          </button>
        )}
      </div>

      <p
        id={feedbackId}
        className={`fd-auth-field-feedback${message ? " fd-auth-field-feedback--error" : ""}`}
      >
        {message || (isPassword && register ? "От 15 до 128 символов" : "")}
      </p>
    </div>
  );
}

// Общая форма входа и регистрации.
export function AuthEntry({
  mode,
  onModeChange,
  onLogin,
  onRegister,
}: AuthEntryProps) {
  const id = useId();
  const register = mode === "register";

  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [retryUntil, setRetryUntil] = useState({
    login: 0,
    register: 0,
  });
  const [now, setNow] = useState(() => Date.now());
  const remaining = Math.max(0, Math.ceil((retryUntil[mode] - now) / 1000));

  // Ref блокирует повторную отправку сразу, до следующего рендера React.
  const busy = useRef(false);
  const alive = useRef(false);
  const help = useRef<HTMLDialogElement>(null);
  const formRef = useRef<HTMLFormElement>(null);

  useEffect(() => {
    alive.current = true;

    return () => {
      alive.current = false;
    };
  }, []);

  // Считаем по времени, а не числу срабатываний таймера:
  // фоновые вкладки могут замедлять таймеры.
  useEffect(() => {
    if (!Object.values(retryUntil).some((deadline) => deadline > Date.now())) {
      return;
    }

    const timer = window.setInterval(() => {
      const current = Date.now();
      setNow(current);

      if (Object.values(retryUntil).every((deadline) => deadline <= current)) {
        window.clearInterval(timer);
      }
    }, 250);

    return () => window.clearInterval(timer);
  }, [retryUntil]);

  // Сохраняем фактические значения, включая подставленные браузером.
  function syncFormValues() {
    const values = readFormValues(formRef.current, { email, name, password });
    setEmail(values.email);
    setName(values.name);
    setPassword(values.password);
    return values;
  }

  // При переключении сохраняем почту и имя, а пароль и сообщения очищаем.
  function switchMode(next: AuthMode) {
    if (busy.current || next === mode) return;

    const values = readFormValues(formRef.current, { email, name, password });
    setEmail(values.email);
    setName(values.name);
    setPassword("");
    setShowPassword(false);
    setFieldErrors({});
    setError("");
    onModeChange(next);
  }

  function clearFieldError(field: Field) {
    setFieldErrors((previous) => ({
      ...previous,
      [field]: undefined,
    }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (busy.current || remaining > 0) return;

    const form = event.currentTarget;
    const values = syncFormValues();
    const address = values.email.trim();
    const emailInput = form.elements.namedItem("email") as HTMLInputElement;

    // Клиентские проверки дают быструю обратную связь.
    // Сервер проверяет данные снова.
    const errors: FieldErrors = {};

    if (register && !values.name.trim()) {
      errors.display_name = "Укажите имя.";
    }

    if (register && Array.from(values.name.trim()).length > 100) {
      errors.display_name = "Имя должно содержать не более 100 символов.";
    }

    if (!address || emailInput.validity.typeMismatch || address.length > 254) {
      errors.email = "Укажите корректный адрес электронной почты.";
    }

    const length = Array.from(values.password).length;

    if (!length) {
      errors.password = "Введите пароль.";
    } else if (register && length < 15) {
      errors.password = weakPasswordMessages.too_short;
    } else if (length > 128) {
      errors.password = weakPasswordMessages.too_long;
    }

    setFieldErrors(errors);
    setError("");

    const first = Object.keys(errors)[0];

    if (first) {
      (form.elements.namedItem(first) as HTMLInputElement)?.focus();
      return;
    }

    busy.current = true;
    setSubmitting(true);

    try {
      if (register) {
        await onRegister({
          email: address,
          display_name: values.name.trim(),
          password: values.password,
        });
      } else {
        await onLogin({
          email: address,
          password: values.password,
        });
      }

      if (alive.current) setPassword("");
    } catch (failure) {
      if (
        !alive.current ||
        ((failure instanceof DOMException || failure instanceof Error) &&
          failure.name === "AbortError")
      ) {
        return;
      }

      if (failure instanceof ApiRequestError) {
        if (failure.code === "email_taken") {
          setFieldErrors({
            email: "Этот адрес уже зарегистрирован.",
          });
          return;
        }

        if (failure.code === "weak_password") {
          const reason = failure.details?.reason;

          setFieldErrors({
            password:
              typeof reason === "string" &&
              Object.hasOwn(weakPasswordMessages, reason)
                ? weakPasswordMessages[reason]
                : "Выберите другой пароль.",
          });
          return;
        }

        if (failure.status === 429) {
          const seconds = failure.retryAfterSeconds;

          if (seconds !== undefined && seconds > 0) {
            const current = Date.now();

            setNow(current);
            setRetryUntil((previous) => ({
              ...previous,
              [mode]: current + seconds * 1000,
            }));
          }

          setError("Слишком много попыток. Попробуйте позже.");
          return;
        }

        if (failure.code === "invalid_credentials") {
          // При неверных данных входа очищаем оба поля одинаково.
          setEmail("");
          setPassword("");
          setShowPassword(false);
          setError("Неверный email или пароль.");
          return;
        }

        if (failure.code === "registration_closed") {
          setError("Регистрация временно закрыта. Попробуйте позже.");
          return;
        }
      }

      // Не выводим произвольные длинные сообщения и внутренние сведения сервера.
      setError(
        failure instanceof ApiRequestError
          ? "Не удалось выполнить действие. Попробуйте ещё раз."
          : getApiErrorMessage(
              failure,
              "Не удалось выполнить действие. Попробуйте ещё раз.",
            ),
      );
    } finally {
      busy.current = false;

      if (alive.current) setSubmitting(false);
    }
  }

  // При ручном вводе также подхватываем автозаполнение остальных полей.
  function handleFieldChange(fieldName: Field) {
    syncFormValues();
    clearFieldError(fieldName);
  }

  function togglePassword() {
    syncFormValues();
    setShowPassword(!showPassword);
  }

  return (
    <>
      <header className="fd-auth-heading">
        <h2>{register ? "Создайте аккаунт" : "Добро пожаловать!"}</h2>

        <p>
          {register
            ? "Зарегистрируйтесь, чтобы работать со своими учебными материалами."
            : "Войдите в свой аккаунт, чтобы продолжить работу в FinDocs."}
        </p>
      </header>

      <nav className="fd-auth-nav" aria-label="Вход и регистрация">
        <button
          type="button"
          aria-current={!register ? "page" : undefined}
          disabled={submitting}
          onClick={() => switchMode("login")}
        >
          Вход
        </button>

        <button
          type="button"
          aria-current={register ? "page" : undefined}
          disabled={submitting}
          onClick={() => switchMode("register")}
        >
          Регистрация
        </button>
      </nav>

      <form
        ref={formRef}
        className="fd-auth-form"
        onSubmit={submit}
        noValidate
        aria-busy={submitting}
        aria-label={register ? "Регистрация" : "Вход"}
      >
        <fieldset className="fd-auth-fields" disabled={submitting}>
          <legend className="fd-auth-sr-only">Данные аккаунта</legend>

          {register && (
            <AuthField
              id={id}
              fieldName="display_name"
              label="Имя"
              value={name}
              message={fieldErrors.display_name}
              register={register}
              showPassword={showPassword}
              onChange={handleFieldChange}
              onToggle={togglePassword}
            />
          )}

          <AuthField
            id={id}
            fieldName="email"
            label="Почта"
            value={email}
            message={fieldErrors.email}
            register={register}
            showPassword={showPassword}
            onChange={handleFieldChange}
            onToggle={togglePassword}
          />

          <AuthField
            id={id}
            fieldName="password"
            label="Пароль"
            value={password}
            message={fieldErrors.password}
            register={register}
            showPassword={showPassword}
            onChange={handleFieldChange}
            onToggle={togglePassword}
          />

          {!register && (
            <button
              type="button"
              className="fd-auth-forgot"
              onClick={() => help.current?.showModal()}
            >
              Забыли пароль?
            </button>
          )}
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
            ? register
              ? "Создаём аккаунт…"
              : "Входим…"
            : remaining > 0
              ? `Повторить через ${remaining} с`
              : register
                ? "Зарегистрироваться"
                : "Войти"}
        </button>
      </form>

      <dialog
        className="fd-auth-help"
        ref={help}
        aria-labelledby={`${id}-help-title`}
      >
        <button
          className="fd-auth-help-close"
          type="button"
          aria-label="Закрыть инструкцию"
          onClick={() => help.current?.close()}
        >
          <Icon name="x" size={24} />
        </button>

        <h2 id={`${id}-help-title`}>Как восстановить доступ</h2>

        <p>
          Обратитесь к администратору FinDocs. Для восстановления понадобятся
          ваш email и сохранённый код восстановления.
        </p>

        <p>
          Администратор передаст одноразовую ссылку для установки нового пароля.
          Ссылка действует 30 минут.
        </p>
      </dialog>
    </>
  );
}
