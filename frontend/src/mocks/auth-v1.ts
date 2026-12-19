import sessionFixture from "../../../qa/contracts/fixtures/session.json";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import errorFixture from "../../../qa/contracts/fixtures/error_response.json";
import recoveryFixture from "../../../qa/contracts/fixtures/recovery_code_response.json";
import type { AuthResponse, User } from "../types/api-v1";
import { CSRF_HEADER_NAME } from "../api/csrf";

// Только демонстрационные данные. Реальные пароли здесь использовать не нужно.
export const MOCK_EMAIL = authFixture.user.email;
export const MOCK_PASSWORD = "demo-password-for-findocs";
export const MOCK_RESET_TOKEN = "findocs_mock_reset_token_01234567890123456789";

type Account = {
  user: User;
  workspaceId: string;
  passwordHash: string;
};

// Это сценарий интерфейса, а не реализация безопасности сервера:
// нет настоящей HttpOnly-сессии, проверки Origin, IP-лимитов и списка утечек.
// Каждый экземпляр изолирован. При перезагрузке страницы данные исчезнут.
export function createAuthMock(registrationOpen = true) {
  const accounts = new Map<string, Account>();
  let session: AuthResponse | null = null;
  let resetTokenUsed = false;
  let sessionId: string | null = null;

  // В памяти держим только отпечаток, не исходный пароль.
  // SHA-256 здесь не заменяет серверный Argon2id и не используется в production.
  async function digest(password: string) {
    const bytes = new TextEncoder().encode(password);
    const hash = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(hash), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  }

  const initialized = digest(MOCK_PASSWORD).then((passwordHash) => {
    accounts.set(MOCK_EMAIL, {
      user: { ...authFixture.user },
      workspaceId: authFixture.personal_workspace_id,
      passwordHash,
    });
  });

  function json(body: unknown, status = 200) {
    return new Response(JSON.stringify(body), {
      status,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
      },
    });
  }

  function fail(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
  ) {
    // Берём форму ошибки из Q1, но не переносим чужие details из фикстуры.
    return json(
      {
        error: {
          ...errorFixture.error,
          code,
          message,
          details,
          request_id: crypto.randomUUID(),
        },
      },
      status,
    );
  }

  function beginSession(account: Account): AuthResponse {
    sessionId = crypto.randomUUID();
    session = {
      ...authFixture,
      user: { ...account.user },
      personal_workspace_id: account.workspaceId,
      session_expires_at: new Date(Date.now() + 7 * 86400_000).toISOString(),
      csrf_token: crypto.randomUUID(),
    };

    // Имитируем только доступную JS cookie CSRF. Cookie сессии не создаём.
    document.cookie = `findocs_csrf=${session.csrf_token}; Path=/; SameSite=Lax`;

    return session;
  }

  function endSession() {
    session = null;
    sessionId = null;
    document.cookie = "findocs_csrf=; Path=/; Max-Age=0; SameSite=Lax";
  }

  function recoveryCode() {
    const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789";
    const bytes = crypto.getRandomValues(new Uint8Array(20));
    const letters = Array.from(
      bytes,
      (byte) => alphabet[byte % alphabet.length],
    );

    return {
      ...recoveryFixture,
      recovery_code: Array.from({ length: 5 }, (_, i) =>
        letters.slice(i * 4, i * 4 + 4).join(""),
      ).join("-"),
    };
  }

  function passwordError(password: string) {
    const length = Array.from(password).length;
    if (length >= 15 && length <= 128) return null;

    return fail(
      422,
      "weak_password",
      "Пароль должен содержать 15–128 символов.",
      {
        reason: length < 15 ? "too_short" : "too_long",
      },
    );
  }

  // Путь приходит от клиента без базового /api: /v1/auth/...
  return async function mockRequest(path: string, options: RequestInit = {}) {
    await initialized;
    options.signal?.throwIfAborted();

    const method = (options.method || "GET").toUpperCase();

    if (path === "/v1/auth/me" && method === "GET") {
      if (session && Date.parse(session.session_expires_at) <= Date.now()) {
        endSession();
      }

      return session
        ? json(session)
        : fail(401, "unauthenticated", "Необходимо войти в аккаунт.");
    }

    const accountRoute =
      (path === "/v1/users/me" && ["PATCH", "DELETE"].includes(method)) ||
      (path === "/v1/auth/sessions" && method === "GET") ||
      (path.startsWith("/v1/auth/sessions/") && method === "DELETE") ||
      ([
        "/v1/auth/logout-all",
        "/v1/auth/password/change",
        "/v1/auth/recovery-code",
      ].includes(path) &&
        method === "POST");
    if (accountRoute) {
      if (!session) return fail(401, "unauthenticated", "Необходимо войти.");
      const previous = session;
      if (method === "GET")
        return json({
          items: [
            {
              ...sessionFixture,
              id: sessionId,
              current: true,
              expires_at: session.session_expires_at,
            },
          ],
        });
      if (
        new Headers(options.headers).get(CSRF_HEADER_NAME) !==
        session.csrf_token
      )
        return fail(403, "csrf_failed", "Не удалось проверить запрос.");
      if (path === "/v1/auth/logout-all") {
        endSession();
        return new Response(null, { status: 204 });
      }
      if (method === "DELETE" && path.startsWith("/v1/auth/sessions/")) {
        if (decodeURIComponent(path.split("/").at(-1)!) !== sessionId)
          return fail(404, "session_not_found", "Сессия не найдена.");
        endSession();
        return new Response(null, { status: 204 });
      }
      let body: Record<string, unknown>;
      try {
        const parsed: unknown = JSON.parse(String(options.body));
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
          throw new Error();
        body = parsed as Record<string, unknown>;
      } catch {
        return fail(422, "validation_error", "Проверьте введённые данные.");
      }
      const account = accounts.get(previous.user.email)!;
      if (path === "/v1/users/me" && method === "PATCH") {
        if (
          typeof body.display_name !== "string" ||
          !body.display_name.trim() ||
          Array.from(body.display_name.trim()).length > 100
        )
          return fail(422, "validation_error", "Проверьте имя.");
        account.user = {
          ...account.user,
          display_name: body.display_name.trim(),
        };
        session.user = { ...account.user };
        return json(account.user);
      }
      const current =
        path === "/v1/auth/password/change"
          ? body.current_password
          : body.password;
      if (
        typeof current !== "string" ||
        Array.from(current).length < 1 ||
        Array.from(current).length > 128
      )
        return fail(422, "validation_error", "Укажите текущий пароль.");
      const hash = await digest(current);
      options.signal?.throwIfAborted();
      if (session !== previous)
        return fail(401, "session_expired", "Сессия изменена.");
      if (hash !== account.passwordHash)
        return fail(401, "invalid_credentials", "Неверный текущий пароль.");
      if (path === "/v1/users/me" && method === "DELETE") {
        if (previous.user.email === MOCK_EMAIL) resetTokenUsed = true;
        accounts.delete(previous.user.email);
        endSession();
        return new Response(null, { status: 204 });
      }
      if (path === "/v1/auth/recovery-code") return json(recoveryCode());
      if (typeof body.new_password !== "string")
        return fail(422, "validation_error", "Укажите новый пароль.");
      const problem = passwordError(body.new_password);
      if (problem) return problem;
      const changed = await digest(body.new_password);
      options.signal?.throwIfAborted();
      if (session !== previous)
        return fail(401, "session_expired", "Сессия изменена.");
      account.passwordHash = changed;
      return new Response(null, { status: 204 });
    }

    if (path === "/v1/auth/logout" && method === "POST") {
      if (!session) return fail(401, "unauthenticated", "Необходимо войти.");

      if (
        new Headers(options.headers).get(CSRF_HEADER_NAME) !==
        session.csrf_token
      ) {
        return fail(403, "csrf_failed", "Не удалось проверить запрос.");
      }

      endSession();
      return new Response(null, { status: 204 });
    }

    if (
      method !== "POST" ||
      ![
        "/v1/auth/login",
        "/v1/auth/register",
        "/v1/auth/password/set",
      ].includes(path)
    ) {
      // Неизвестные маршруты не отправляются на настоящий backend.
      return fail(
        501,
        "mock_not_implemented",
        "Этот маршрут ещё не реализован в mock.",
      );
    }

    let body: Record<string, unknown>;

    try {
      const value: unknown = JSON.parse(String(options.body));

      if (!value || typeof value !== "object" || Array.isArray(value)) {
        throw new Error();
      }

      body = value as Record<string, unknown>;
    } catch {
      return fail(422, "validation_error", "Некорректное тело запроса.");
    }

    if (path === "/v1/auth/password/set") {
      if (resetTokenUsed || body.token !== MOCK_RESET_TOKEN) {
        return fail(
          400,
          "invalid_or_expired_token",
          "Ссылка недействительна или устарела.",
        );
      }

      if (typeof body.new_password !== "string") {
        return fail(422, "validation_error", "Укажите новый пароль.");
      }

      const error = passwordError(body.new_password);
      if (error) return error;

      const hash = await digest(body.new_password);
      options.signal?.throwIfAborted();

      // Другой параллельный запрос мог уже использовать этот токен.
      if (resetTokenUsed) {
        return fail(
          400,
          "invalid_or_expired_token",
          "Ссылка недействительна или устарела.",
        );
      }

      accounts.get(MOCK_EMAIL)!.passwordHash = hash;
      resetTokenUsed = true;
      endSession();

      return json(recoveryCode());
    }

    if (typeof body.email !== "string" || typeof body.password !== "string") {
      return fail(422, "validation_error", "Укажите email и пароль.");
    }

    const email = body.email.trim().toLowerCase();
    const account = accounts.get(email);

    if (path === "/v1/auth/login") {
      const hash = await digest(body.password);
      options.signal?.throwIfAborted();

      if (!account || account.passwordHash !== hash) {
        return fail(401, "invalid_credentials", "Неверный email или пароль.");
      }

      return json(beginSession(account));
    }

    if (!registrationOpen) {
      return fail(403, "registration_closed", "Регистрация закрыта.");
    }

    if (account) {
      return fail(409, "email_taken", "Этот email уже зарегистрирован.");
    }

    if (
      typeof body.display_name !== "string" ||
      !body.display_name.trim() ||
      !email.includes("@")
    ) {
      return fail(422, "validation_error", "Проверьте имя и email.");
    }

    const error = passwordError(body.password);
    if (error) return error;

    const passwordHash = await digest(body.password);
    options.signal?.throwIfAborted();

    // Перепроверяем после await: два запроса не создадут дубликат.
    if (accounts.has(email)) {
      return fail(409, "email_taken", "Этот email уже зарегистрирован.");
    }

    const created: Account = {
      user: {
        id: crypto.randomUUID(),
        email,
        display_name: body.display_name.trim(),
        created_at: new Date().toISOString(),
      },
      workspaceId: crypto.randomUUID(),
      passwordHash,
    };

    accounts.set(email, created);

    return json({ ...beginSession(created), ...recoveryCode() }, 201);
  };
}

// Единственный экземпляр для приложения; factory выше изолирует сценарии тестов.
export const authMockRequest = createAuthMock();
