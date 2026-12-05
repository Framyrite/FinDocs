import { authApi } from "../api/auth";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../api/errors";
import { onSessionExpired } from "../api/session-events";
import type {
  AuthResponse,
  LoginRequest,
  RegisterRequest,
  TokenPasswordRequest,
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
  isSubmitting: boolean;
  sessionVersion: number;
  sessionSignal: AbortSignal;
};

// Отдельный экземпляр на Provider: нет общего пользователя между деревьями React.
export function createAuthStore() {
  const listeners = new Set<() => void>();
  let privateController = new AbortController();
  let operation: AbortController | null = null;
  let unsubscribe: (() => void) | null = null;
  let expiryTimer: ReturnType<typeof setTimeout> | undefined;
  let active = false;

  let snapshot: AuthSnapshot = {
    status: "checking",
    session: null,
    error: null,
    isSubmitting: false,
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
    clearTimeout(expiryTimer);
    privateController.abort();
    privateController = new AbortController();

    update({
      status,
      session,
      error,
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

  // Длинные сроки разбиваем на интервалы: браузер ограничивает setTimeout.
  function watchExpiry(expiresAt: number) {
    const remaining = expiresAt - Date.now();

    if (remaining <= 0) {
      clearSession();
      return;
    }

    expiryTimer = setTimeout(
      () => watchExpiry(expiresAt),
      Math.min(remaining, 2_147_483_647),
    );
  }

  function acceptSession(response: AuthResponse) {
    const expiresAt = Date.parse(response.session_expires_at);

    if (!Number.isFinite(expiresAt)) {
      throw new ApiResponseError(200);
    }

    if (expiresAt <= Date.now()) {
      clearSession();

      throw new ApiRequestError(
        401,
        "session_expired",
        "Сессия истекла. Войдите снова.",
        { code: "session_expired" },
      );
    }

    // Явно выбираем поля: RegisterResponse не сохранит здесь recovery_code.
    replaceSession("authenticated", {
      user: { ...response.user },
      personal_workspace_id: response.personal_workspace_id,
      session_expires_at: response.session_expires_at,
    });

    watchExpiry(expiresAt);
  }

  function begin() {
    if (!active) {
      throw new DOMException("AuthProvider отключён", "AbortError");
    }

    operation?.abort();

    const controller = new AbortController();
    operation = controller;

    return controller;
  }

  function isCurrent(controller: AbortController) {
    return active && operation === controller && !controller.signal.aborted;
  }

  async function refreshSession() {
    const controller = begin();

    replaceSession("checking", null);
    update({ isSubmitting: false });

    try {
      const response = await authApi.getMe(controller.signal);

      if (isCurrent(controller)) {
        acceptSession(response);
      }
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
      }
    } finally {
      if (operation === controller) {
        operation = null;
      }
    }
  }

  async function submit<T, R>(
    request: (signal: AbortSignal) => Promise<T>,
    accept: (result: T) => R,
  ): Promise<R> {
    if (snapshot.isSubmitting) {
      throw new Error("Дождитесь завершения предыдущего действия.");
    }

    const controller = begin();

    // Вход отменяет первоначальную проверку: её состояние ожидания тоже снимаем.
    if (snapshot.status === "checking" || snapshot.status === "error") {
      replaceSession("anonymous", null);
    }

    update({ isSubmitting: true });

    try {
      const result = await request(controller.signal);

      // Даже если transport проигнорировал abort, старый ответ не принимаем.
      if (!isCurrent(controller)) {
        throw new DOMException("Запрос отменён", "AbortError");
      }

      return accept(result);
    } finally {
      if (operation === controller) {
        operation = null;
        update({ isSubmitting: false });
      }
    }
  }

  function stop() {
    active = false;
    unsubscribe?.();
    unsubscribe = null;

    clearTimeout(expiryTimer);
    operation?.abort();
    operation = null;
    privateController.abort();
  }

  return {
    getSnapshot: () => snapshot,

    subscribe(listener: () => void) {
      listeners.add(listener);

      return () => {
        listeners.delete(listener);
      };
    },

    start() {
      if (!active) {
        active = true;
        unsubscribe = onSessionExpired(clearSession);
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
    },

    login: (data: LoginRequest) =>
      submit((signal) => authApi.login(data, signal), acceptSession),

    register: (data: RegisterRequest) =>
      submit(
        (signal) => authApi.register(data, signal),
        (response) => {
          acceptSession(response);
          return response.recovery_code;
        },
      ),

    // При сбое logout сессия сохраняется; UI сможет предложить повторить выход.
    logout: () => submit((signal) => authApi.logout(signal), clearSession),

    setPassword: (data: TokenPasswordRequest) =>
      submit(
        (signal) => authApi.setPasswordWithToken(data, signal),
        (response) => {
          clearSession();
          return response.recovery_code;
        },
      ),
  };
}

export type AuthStore = ReturnType<typeof createAuthStore>;
