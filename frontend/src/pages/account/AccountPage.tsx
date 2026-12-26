import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Navigate, useBlocker, useBeforeUnload } from "react-router-dom";
import { accountApi } from "../../api/account";
import { ApiRequestError } from "../../api/errors";
import { useAuth } from "../../auth/auth-context";
import { getLoginReturnState } from "../../auth/auth-navigation";
import {
  getNewPasswordError,
  PASSWORD_HINT,
  PASSWORD_MAX_LENGTH,
} from "../../auth/password-policy";
import { WorkspaceContext } from "../../workspaces/workspace-context";
import { useWorkspace } from "../../hooks/useWorkspace";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import { ApiProblem, RequestDiagnostics } from "../../components/ApiProblem";
import { RecoveryCode } from "../auth/RecoveryCode";
import type { Session } from "../../types/api-v1";
import "../../App.css";
import "../auth/auth.css";
import "./account.css";

function PasswordField({
  name,
  label,
  fresh = false,
}: {
  name: string;
  label: string;
  fresh?: boolean;
}) {
  const id = useId();
  const [visible, setVisible] = useState(false);
  return (
    <div className="account-field">
      <label htmlFor={id}>{label}</label>
      <span className="account-password">
        <input
          id={id}
          name={name}
          type={visible ? "text" : "password"}
          autoComplete={fresh ? "new-password" : "current-password"}
        />
        <button
          type="button"
          className="upload-cancel-button"
          aria-label={`${visible ? "Скрыть" : "Показать"}: ${label.toLowerCase()}`}
          onClick={() => setVisible((value) => !value)}
        >
          {visible ? "Скрыть" : "Показать"}
        </button>
      </span>
      {fresh && <small>{PASSWORD_HINT}</small>}
    </div>
  );
}

const date = (value: string) => new Date(value).toLocaleString("ru-RU");
const field = (form: HTMLFormElement, name: string) =>
  String(new FormData(form).get(name) ?? "");
const aborted = (error: unknown) =>
  error instanceof Error && error.name === "AbortError";

// Страница сама проверяет авторизацию и остаётся смонтированной при checking.
// Так одноразовый код скрывается, но не теряется при подтверждении той же личности.
export function AccountPage() {
  const auth = useAuth();
  const { cancelPendingAction } = auth;
  const alive = useRef(false);
  // Локальная блокировка охватывает POST и проверку владельца результата.
  const issuingRef = useRef(false);
  const [issuingCode, setIssuingCode] = useState(false);
  const [code, setCode] = useState<{
    value: string;
    owner: AbortSignal;
  } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteFailure, setDeleteFailure] = useState<unknown>(null);
  const [deleteValidation, setDeleteValidation] = useState("");
  const [failure, setFailure] = useState<unknown>(null);
  const [notice, setNotice] = useState("");
  const [validation, setValidation] = useState("");
  const [revision, setRevision] = useState(0);
  const [sessions, setSessions] = useState<{
    owner: AbortSignal;
    items: Session[];
    loading: boolean;
    failure: unknown;
  } | null>(null);
  const currentUserId = auth.session?.user.id;
  const navigationLocked =
    auth.status !== "anonymous" &&
    (issuingCode || Boolean(code && !code.owner.aborted));
  const blocker = useBlocker(navigationLocked);
  useEffect(() => {
    if (blocker.state === "blocked") blocker.reset();
  }, [blocker]);
  useBeforeUnload(
    useCallback((event) => {
      if (!issuingRef.current) return;
      event.preventDefault();
      event.returnValue = "";
    }, []),
  );

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      cancelPendingAction();
    };
  }, [cancelPendingAction]);

  useEffect(() => {
    if (!code) return;
    const forget = () => setCode(null);
    code.owner.addEventListener("abort", forget, { once: true });
    return () => code.owner.removeEventListener("abort", forget);
  }, [code]);

  useEffect(() => {
    if (
      auth.status !== "authenticated" ||
      !currentUserId ||
      auth.sessionSignal.aborted
    )
      return;
    const owner = auth.sessionSignal;
    const controller = new AbortController();
    const abort = () => controller.abort();
    owner.addEventListener("abort", abort, { once: true });
    void (async () => {
      try {
        const result = await accountApi.listSessions(controller.signal);
        if (!controller.signal.aborted)
          setSessions({
            owner,
            items: result.items,
            loading: false,
            failure: null,
          });
      } catch (error) {
        if (!controller.signal.aborted)
          setSessions({ owner, items: [], loading: false, failure: error });
      }
    })();
    return () => {
      owner.removeEventListener("abort", abort);
      abort();
    };
  }, [auth.status, currentUserId, auth.sessionSignal, revision]);

  function reloadSessions() {
    setSessions(null);
    setRevision((value) => value + 1);
  }

  async function run(
    action: () => Promise<void>,
    success: string,
    form?: HTMLFormElement,
  ) {
    if (auth.isSubmitting) return;
    setFailure(null);
    setValidation("");
    setNotice("");
    try {
      await action();
      if (alive.current) {
        setNotice(success);
        reloadSessions();
      }
    } catch (error) {
      if (!alive.current || aborted(error)) return;
      setFailure(error);
      if (
        error instanceof ApiRequestError &&
        error.status === 409 &&
        error.code === "version_conflict"
      )
        await auth.refreshSession();
      if (error instanceof ApiRequestError && error.status === 404)
        reloadSessions();
    } finally {
      // Берём пароль из DOM при submit, после завершения удаляем из полей.
      form?.reset();
    }
  }

  async function deleteAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (auth.isSubmitting) return;
    const form = event.currentTarget;
    const password = field(form, "password");
    setDeleteFailure(null);
    setDeleteValidation("");
    if (!password || Array.from(password).length > PASSWORD_MAX_LENGTH) {
      setDeleteValidation("Введите текущий пароль: от 1 до 128 символов.");
      form.reset();
      return;
    }
    try {
      await auth.deleteAccount(password);
    } catch (error) {
      if (alive.current && !aborted(error)) setDeleteFailure(error);
    } finally {
      form.reset();
    }
  }

  function profile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = field(event.currentTarget, "display_name").trim();
    if (!name || Array.from(name).length > 100) {
      setValidation("Имя должно содержать от 1 до 100 символов.");
      return;
    }
    void run(
      () => auth.updateProfile({ display_name: name }),
      "Имя сохранено.",
    );
  }

  function password(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const current_password = field(form, "current_password");
    const new_password = field(form, "new_password");
    const problem =
      !current_password ||
      Array.from(current_password).length > PASSWORD_MAX_LENGTH
        ? "Введите текущий пароль: от 1 до 128 символов."
        : getNewPasswordError(new_password);
    if (problem) {
      setValidation(problem);
      return;
    }
    void run(
      () => auth.changePassword({ current_password, new_password }),
      "Пароль изменён. Остальные сессии завершены.",
      form,
    );
  }

  function recovery(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (issuingRef.current || auth.isSubmitting) return;
    const form = event.currentTarget;
    const password = field(form, "password");
    if (!password || Array.from(password).length > PASSWORD_MAX_LENGTH) {
      setValidation("Введите текущий пароль: от 1 до 128 символов.");
      return;
    }
    if (
      !window.confirm(
        "Выпустить новый код восстановления? Предыдущий код перестанет действовать.",
      )
    )
      return;
    issuingRef.current = true;
    setIssuingCode(true);
    void run(
      async () => {
        const value = await auth.regenerateRecoveryCode({ password });
        if (alive.current) {
          setCode({ value, owner: auth.getIdentitySignal() });
          // Подтверждаем владельца cookie перед показом одноразового результата.
          // При сбое код остаётся скрытым до ручной перепроверки той же личности.
          await auth.refreshSession();
        }
      },
      "",
      form,
    ).finally(() => {
      issuingRef.current = false;
      if (alive.current) setIssuingCode(false);
    });
  }

  const validCode = code && !code.owner.aborted ? code : null;
  const authenticated =
    auth.status === "authenticated" &&
    auth.session &&
    !auth.sessionSignal.aborted;
  const visibleSessions =
    sessions?.owner === auth.sessionSignal ? sessions : null;

  return (
    <>
      {/* При checking код убирается из DOM; подтверждение и beforeunload остаются. */}
      {validCode && (
        <div className={authenticated ? "account-recovery" : undefined}>
          <RecoveryCode
            key={validCode.value}
            code={validCode.value}
            concealed={!authenticated}
            onConfirm={() => {
              setCode(null);
              setNotice(
                "Новый код восстановления сохранён. Предыдущий код больше не действует.",
              );
            }}
          />
        </div>
      )}
      {auth.status === "anonymous" ? (
        <Navigate to="/login" replace state={getLoginReturnState("/account")} />
      ) : auth.status === "checking" ? (
        <main className="auth-state" role="status">
          Проверяем сессию…
        </main>
      ) : auth.status === "error" ? (
        <main className="auth-state">
          <h1>Сервис недоступен</h1>
          <p role="alert">{auth.error}</p>
          <RequestDiagnostics requestId={auth.errorRequestId} />
          <button onClick={() => void auth.refreshSession()}>Повторить</button>
        </main>
      ) : authenticated && !validCode ? (
        <div className="app-shell account-page">
          <AccountHeader
            id={auth.session!.personal_workspace_id}
            signal={auth.sessionSignal}
          />
          <main className="account-main">
            <h1>Аккаунт</h1>
            {issuingCode && (
              <p role="status" className="account-notice">
                Выпускаем код восстановления. Дождитесь завершения — переходы
                временно заблокированы.
              </p>
            )}
            {notice && (
              <p role="status" className="account-notice">
                {notice}
              </p>
            )}
            {validation && (
              <p role="alert" className="account-error">
                {validation}
              </p>
            )}
            <ApiProblem
              failure={failure}
              fallback="Не удалось выполнить действие. Попробуйте снова."
            />
            <div className="account-grid">
              <section
                className="account-card"
                aria-labelledby="account-profile"
              >
                <h2 id="account-profile">Профиль</h2>
                <form noValidate onSubmit={profile}>
                  <fieldset disabled={auth.isSubmitting}>
                    <label className="account-field">
                      Имя
                      <input
                        name="display_name"
                        autoComplete="name"
                        defaultValue={auth.session!.user.display_name}
                      />
                    </label>
                    <label className="account-field">
                      Почта
                      <input
                        type="email"
                        value={auth.session!.user.email}
                        readOnly
                      />
                    </label>
                    <button className="upload-button" type="submit">
                      Сохранить имя
                    </button>
                  </fieldset>
                </form>
              </section>
              <section
                className="account-card"
                aria-labelledby="account-password"
              >
                <h2 id="account-password">Смена пароля</h2>
                <form noValidate onSubmit={password}>
                  <fieldset disabled={auth.isSubmitting}>
                    <PasswordField
                      name="current_password"
                      label="Текущий пароль"
                    />
                    <PasswordField
                      name="new_password"
                      label="Новый пароль"
                      fresh
                    />
                    <p>
                      Остальные сессии будут завершены. На этом устройстве вы
                      останетесь в аккаунте.
                    </p>
                    <button className="upload-button" type="submit">
                      Изменить пароль
                    </button>
                  </fieldset>
                </form>
              </section>
              <section className="account-card" aria-labelledby="account-code">
                <h2 id="account-code">Код восстановления</h2>
                <p>Новый код заменит предыдущий и будет показан один раз.</p>
                <form noValidate onSubmit={recovery}>
                  <fieldset disabled={auth.isSubmitting}>
                    <PasswordField
                      name="password"
                      label="Пароль для нового кода"
                    />
                    <button className="upload-button" type="submit">
                      Выпустить новый код
                    </button>
                  </fieldset>
                </form>
              </section>
              <section
                className="account-card account-sessions"
                aria-labelledby="account-sessions"
              >
                <h2 id="account-sessions">Активные сессии</h2>
                {!visibleSessions ? (
                  <p role="status">Загружаем сессии…</p>
                ) : visibleSessions.failure ? (
                  <ApiProblem
                    failure={visibleSessions.failure}
                    fallback="Не удалось загрузить сессии."
                    onRetry={reloadSessions}
                  />
                ) : (
                  <ul>
                    {visibleSessions.items.map((item) => (
                      <li key={item.id}>
                        <div>
                          <strong>
                            {item.current ? "Текущая сессия" : "Другая сессия"}
                          </strong>
                          <p>{item.user_agent || "Устройство не определено"}</p>
                          <p>Создана: {date(item.created_at)}</p>
                          <p>Последняя активность: {date(item.last_seen_at)}</p>
                          <p>Срок сессии: {date(item.expires_at)}</p>
                        </div>
                        <button
                          type="button"
                          className="upload-cancel-button"
                          disabled={auth.isSubmitting}
                          onClick={() => {
                            if (
                              window.confirm(
                                item.current
                                  ? "Завершить текущую сессию и выйти?"
                                  : "Завершить выбранную сессию?",
                              )
                            )
                              void run(
                                () => auth.revokeSession(item),
                                "Сессия завершена.",
                              );
                          }}
                        >
                          {item.current
                            ? "Завершить текущую сессию"
                            : "Завершить сессию"}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="account-session-actions">
                  <button
                    type="button"
                    className="upload-cancel-button"
                    disabled={auth.isSubmitting}
                    onClick={reloadSessions}
                  >
                    Обновить список сессий
                  </button>
                  <button
                    type="button"
                    className="upload-cancel-button"
                    disabled={auth.isSubmitting}
                    onClick={() => {
                      if (
                        window.confirm(
                          "Выйти из аккаунта на всех устройствах, включая это?",
                        )
                      )
                        void run(auth.logoutAll, "");
                    }}
                  >
                    Выйти на всех устройствах
                  </button>
                </div>
              </section>
              <section
                className="account-card account-danger"
                aria-labelledby="account-delete"
              >
                <h2 id="account-delete">Удалить аккаунт</h2>
                <p>
                  Удаление необратимо. Личное пространство будет очищено. Общие
                  документы сохранятся с обезличенным автором.
                </p>
                {!deleting ? (
                  <button
                    type="button"
                    className="account-danger-button"
                    onClick={() => {
                      setDeleteFailure(null);
                      setDeleteValidation("");
                      setDeleting(true);
                    }}
                  >
                    Удалить аккаунт
                  </button>
                ) : (
                  <form onSubmit={deleteAccount}>
                    <fieldset disabled={auth.isSubmitting}>
                      <PasswordField name="password" label="Текущий пароль" />
                      {deleteValidation && (
                        <p role="alert" className="account-error">
                          {deleteValidation}
                        </p>
                      )}
                      {deleteFailure instanceof ApiRequestError &&
                      deleteFailure.status === 409 &&
                      deleteFailure.code === "ownership_transfer_required" ? (
                        <p role="alert" className="account-error">
                          Перед удалением аккаунта передайте владение каждым
                          общим пространством другому участнику.
                        </p>
                      ) : (
                        <ApiProblem
                          failure={deleteFailure}
                          fallback="Не удалось удалить аккаунт. Попробуйте снова."
                        />
                      )}
                      <button type="submit" className="account-danger-button">
                        Подтвердить удаление
                      </button>
                      <button
                        type="button"
                        className="upload-cancel-button"
                        onClick={() => {
                          setDeleting(false);
                          setDeleteFailure(null);
                          setDeleteValidation("");
                        }}
                      >
                        Отмена
                      </button>
                    </fieldset>
                  </form>
                )}
              </section>
            </div>
          </main>
        </div>
      ) : null}
    </>
  );
}

function AccountHeader({ id, signal }: { id: string; signal: AbortSignal }) {
  const view = useWorkspace(id, signal);
  return (
    <WorkspaceContext value={view}>
      <WorkspaceHeader
        workspaceId={id}
        sessionSignal={signal}
        tab="account"
        canRead
        canWrite={false}
      />
    </WorkspaceContext>
  );
}
