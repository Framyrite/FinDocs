import { clearPendingInvitation } from "../workspaces/pending-invitation";
import { accountApi } from "../api/account";
import { authApi } from "../api/auth";
import { USE_MOCK } from "../api/config";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../api/errors";
import { onSessionExpired } from "../api/session-events";
import { connectSessionSync } from "./session-sync";
import type {
  AuthResponse,
  LoginRequest,
  RegisterRequest,
  TokenPasswordRequest,
  UserPatch,
  User,
  Session,
  PasswordChangeRequest,
  PasswordConfirm,
} from "../types/api-v1";

// Recovery code и CSRF-токен не входят в общее состояние авторизации.
// Для каждого изменяющего запроса клиент самостоятельно читает CSRF-cookie.
export type AuthSession = Pick<
  AuthResponse,
  "user" | "personal_workspace_id" | "session_expires_at"
>;

export type AuthSnapshot = {
  status: "checking" | "anonymous" | "authenticated" | "error";
  session: AuthSession | null;
  error: string | null;
  errorRequestId: string | null;
  isSubmitting: boolean;
  sessionEnded: boolean;
  sessionVersion: number;
  sessionSignal: AbortSignal;
};

// Отдельный экземпляр на Provider: нет общего пользователя между деревьями React.
export function createAuthStore() {
  const listeners = new Set<() => void>();
  let privateController = new AbortController();

  // Этот сигнал принадлежит подтверждённому пользователю, а не запросу auth/me.
  // Одноразовые коды формы хранят сами; здесь остаётся только их срок владения.
  let identityController = new AbortController();
  let confirmedIdentity: string | null = null;
  let syncPending = false;
  let syncTimer: number | null = null;

  let operation: AbortController | null = null;
  let unsubscribe: (() => void) | null = null;
  let sessionSync: ReturnType<typeof connectSessionSync> = null;
  let active = false;

  let snapshot: AuthSnapshot = {
    status: "checking",
    session: null,
    error: null,
    errorRequestId: null,
    isSubmitting: false,
    sessionEnded: false,
    sessionVersion: 0,
    sessionSignal: privateController.signal,
  };

  function update(patch: Partial<AuthSnapshot>) {
    snapshot = { ...snapshot, ...patch };
    for (const listener of listeners) listener();
  }

  // Новый ключ позволит размонтировать приватные экраны целиком.
  // AbortSignal нужен для запросов документов, чатов и других приватных данных.
  function replaceSession(
    status: AuthSnapshot["status"],
    session: AuthSession | null,
    error: string | null = null,
  ) {
    privateController.abort();
    privateController = new AbortController();

    // checking/error ещё не подтверждают смену пользователя.
    if (status === "authenticated" || status === "anonymous") {
      const identity = session
        ? `${session.user.id}:${session.personal_workspace_id}`
        : null;

      if (confirmedIdentity !== null && identity !== confirmedIdentity)
        clearPendingInvitation();
      if (identity !== confirmedIdentity || identityController.signal.aborted) {
        identityController.abort();
        identityController = new AbortController();
        confirmedIdentity = identity;
      }
    }

    update({
      status,
      session,
      error,
      errorRequestId: null,
      sessionVersion: snapshot.sessionVersion + 1,
      sessionSignal: privateController.signal,
    });
  }

  function clearSession() {
    operation?.abort();
    operation = null;
    replaceSession("anonymous", null);
    update({ isSubmitting: false });
  }

  function handleSessionExpired() {
    const hadSession = snapshot.status === "authenticated";
    const hadIdentity = hadSession || confirmedIdentity !== null;
    clearSession();
    if (hadIdentity) update({ sessionEnded: true });

    // Ответ auth/me при перепроверке не рассылаем обратно: иначе вкладки
    // с общей истёкшей cookie запустят бесконечные проверки друг у друга.
    if (hadSession) sessionSync?.publish();
  }

  function acceptSession(response: AuthResponse) {
    // Backend продлевает idle-срок при активности. Первоначальное время
    // не используем как локальный дедлайн и не сравниваем с часами браузера.
    if (!Number.isFinite(Date.parse(response.session_expires_at))) {
      throw new ApiResponseError(200);
    }

    update({ sessionEnded: false });
    // Явно выбираем поля: RegisterResponse не сохранит здесь recovery_code.
    replaceSession("authenticated", {
      user: { ...response.user },
      personal_workspace_id: response.personal_workspace_id,
      session_expires_at: response.session_expires_at,
    });
  }

  function begin() {
    if (!active) throw new DOMException("AuthProvider отключён", "AbortError");

    operation?.abort();

    const controller = new AbortController();
    operation = controller;
    return controller;
  }

  function isCurrent(controller: AbortController) {
    return active && operation === controller && !controller.signal.aborted;
  }

  function deferSync() {
    syncPending = true;

    // Старые приватные данные скрываются сразу, даже пока получаем recovery code.
    if (snapshot.status !== "checking") replaceSession("checking", null);
  }

  function scheduleDeferredSync() {
    if (!active || !syncPending || syncTimer !== null) return;

    // Даём форме получить результат операции и привязать код к его владельцу.
    // Это разовая отложенная проверка, не фоновый polling.
    syncTimer = window.setTimeout(() => {
      syncTimer = null;

      if (active && syncPending && !snapshot.isSubmitting) {
        void refreshSession();
      }
    }, 0);
  }

  async function refreshSession() {
    if (snapshot.isSubmitting) {
      deferSync();
      return;
    }

    syncPending = false;

    if (syncTimer !== null) window.clearTimeout(syncTimer);
    syncTimer = null;

    const controller = begin();
    replaceSession("checking", null);
    update({ isSubmitting: false });

    try {
      const response = await authApi.getMe(controller.signal);
      if (isCurrent(controller)) acceptSession(response);
    } catch (error) {
      if (!isCurrent(controller)) return;

      // Только auth/me: 401 означает отсутствие сессии, 403 —
      // недействительную CSRF-cookie. Обоим случаям нужен новый вход.
      if (
        error instanceof ApiRequestError &&
        (error.status === 401 || error.status === 403)
      ) {
        clearSession();
      } else {
        replaceSession(
          "error",
          null,
          getApiErrorMessage(
            error,
            "Не удалось проверить сессию. Попробуйте ещё раз.",
          ),
        );
        update({
          errorRequestId:
            error instanceof ApiRequestError ? (error.requestId ?? null) : null,
        });
      }
    } finally {
      if (operation === controller) operation = null;
    }
  }

  async function submit<T, R>(
    request: (signal: AbortSignal) => Promise<T>,
    accept: (result: T) => R,
  ): Promise<R> {
    if (snapshot.isSubmitting)
      throw new Error("Дождитесь завершения предыдущего действия.");

    const controller = begin();

    // Вход отменяет первоначальную проверку: её состояние ожидания тоже снимаем.
    if (snapshot.status === "checking" || snapshot.status === "error") {
      replaceSession("anonymous", null);
    }

    update({ isSubmitting: true });

    try {
      const result = await request(controller.signal);

      // Даже если transport проигнорировал abort, старый ответ не принимаем.
      if (!isCurrent(controller))
        throw new DOMException("Запрос отменён", "AbortError");

      return accept(result);
    } finally {
      if (operation === controller) {
        operation = null;
        update({ isSubmitting: false });
        scheduleDeferredSync();
      }
    }
  }

  // Изменяющие операции аккаунта используют тот же механизм отложенной
  // синхронизации, что и регистрация: одноразовый результат не теряем из-за auth/me.
  function accountAction<T, R>(
    request: (signal: AbortSignal) => Promise<T>,
    accept: (value: T, previous: AuthSession) => R,
  ): Promise<R> {
    const previous = snapshot.session;
    if (snapshot.status !== "authenticated" || !previous)
      return Promise.reject(new Error("Необходимо войти в аккаунт."));
    const identity = `${previous.user.id}:${previous.personal_workspace_id}`;
    return submit(request, (result) => {
      if (confirmedIdentity !== identity)
        throw new DOMException("Сессия изменена", "AbortError");
      return accept(result, previous);
    });
  }

  function stop() {
    active = false;
    syncPending = false;

    if (syncTimer !== null) window.clearTimeout(syncTimer);
    syncTimer = null;

    unsubscribe?.();
    unsubscribe = null;
    sessionSync?.close();
    sessionSync = null;
    operation?.abort();
    operation = null;
    privateController.abort();
    identityController.abort();
  }

  return {
    getSnapshot: () => snapshot,

    // Читается сразу после получения кода, без ожидания нового рендера React.
    getIdentitySignal: () => identityController.signal,

    subscribe(listener: () => void) {
      listeners.add(listener);

      return () => {
        listeners.delete(listener);
      };
    },

    start() {
      if (!active) {
        active = true;
        unsubscribe = onSessionExpired(handleSessionExpired);

        // Mock хранит аккаунты отдельно в каждой вкладке и не имитирует
        // общий сервер. Между вкладками синхронизируем настоящий API.
        if (!USE_MOCK) {
          sessionSync = connectSessionSync(() => {
            if (active) void refreshSession();
          });
        }

        void refreshSession();
      }

      return stop;
    },

    refreshSession,

    // Уход со страницы отменяет только отправленное пользователем действие.
    // Первоначальную проверку auth/me этот метод не прерывает.
    cancelPendingAction() {
      if (!snapshot.isSubmitting) return;

      operation?.abort();
      operation = null;
      update({ isSubmitting: false });
      scheduleDeferredSync();
    },

    login: (data: LoginRequest) =>
      submit(
        (signal) => authApi.login(data, signal),
        (response) => {
          acceptSession(response);
          sessionSync?.publish();
        },
      ),

    register: (data: RegisterRequest) =>
      submit(
        (signal) => authApi.register(data, signal),
        (response) => {
          acceptSession(response);
          sessionSync?.publish();
          return response.recovery_code;
        },
      ),

    updateProfile: (data: UserPatch) =>
      accountAction(
        (signal) => accountApi.updateMe(data, signal),
        (user: User, previous) => {
          if (user.id !== previous.user.id) throw new ApiResponseError(200);
          if (
            snapshot.status === "authenticated" &&
            snapshot.session?.user.id === user.id
          )
            update({ session: { ...snapshot.session, user: { ...user } } });
          sessionSync?.publish();
        },
      ),
    changePassword: (data: PasswordChangeRequest) =>
      accountAction(
        (signal) => accountApi.changePassword(data, signal),
        () => {
          sessionSync?.publish();
        },
      ),
    regenerateRecoveryCode: (data: PasswordConfirm) =>
      accountAction(
        (signal) => accountApi.regenerateRecoveryCode(data, signal),
        (response) => {
          sessionSync?.publish();
          return response.recovery_code;
        },
      ),
    revokeSession: (target: Session) =>
      accountAction(
        (signal) => accountApi.revokeSession(target.id, signal),
        () => {
          if (target.current) {
            replaceSession("anonymous", null);
            update({ sessionEnded: false });
          }
          sessionSync?.publish();
        },
      ),
    logoutAll: () =>
      accountAction(
        (signal) => accountApi.logoutAll(signal),
        () => {
          replaceSession("anonymous", null);
          update({ sessionEnded: false });
          sessionSync?.publish();
        },
      ),

    // При сбое logout сессия сохраняется; UI сможет предложить повторить выход.
    logout: () =>
      submit(
        (signal) => authApi.logout(signal),
        () => {
          replaceSession("anonymous", null);
          update({ sessionEnded: false });
          sessionSync?.publish();
        },
      ),

    setPassword: (data: TokenPasswordRequest) =>
      submit(
        (signal) => authApi.setPasswordWithToken(data, signal),
        (response) => {
          replaceSession("anonymous", null);
          update({ sessionEnded: false });
          sessionSync?.publish();
          return response.recovery_code;
        },
      ),
  };
}

export type AuthStore = ReturnType<typeof createAuthStore>;
