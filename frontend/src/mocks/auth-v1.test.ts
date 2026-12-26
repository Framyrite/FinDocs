import { afterEach, describe, expect, it } from "vitest";
import {
  createAuthMock,
  MOCK_EMAIL,
  MOCK_PASSWORD,
  MOCK_RESET_TOKEN,
} from "./auth-v1";
import {
  isAuthResponse,
  isRegisterResponse,
  isRecoveryCodeResponse,
} from "../api/validators-v1";
import { CSRF_HEADER_NAME, readCsrfToken } from "../api/csrf";

function post(body: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(body) };
}

const credentials = {
  email: MOCK_EMAIL,
  password: MOCK_PASSWORD,
};

const registration = {
  email: "new@findocs.example",
  password: MOCK_PASSWORD,
  display_name: "Новый пользователь",
};

// Cookie общая для документа, поэтому очищаем её между сценариями.
afterEach(() => {
  document.cookie = "findocs_csrf=; Path=/; Max-Age=0";
});

describe("Mock авторизации v1", () => {
  it("без сессии возвращает 401", async () => {
    const response = await createAuthMock()("/v1/auth/me");

    expect(response.status).toBe(401);
    expect((await response.json()).error.code).toBe("unauthenticated");
  });

  it("входит по демо-данным и возвращает ту же сессию через me", async () => {
    const mock = createAuthMock();
    const response = await mock("/v1/auth/login", post(credentials));
    const auth = await response.json();

    expect(response.status).toBe(200);
    expect(isAuthResponse(auth)).toBe(true);
    expect(readCsrfToken()).toBe(auth.csrf_token);
    expect(await (await mock("/v1/auth/me")).json()).toEqual(auth);
  });

  it("возвращает одинаковую ошибку для неизвестного email и неверного пароля", async () => {
    const mock = createAuthMock();

    for (const body of [
      { ...credentials, email: "unknown@findocs.example" },
      { ...credentials, password: "wrong" },
    ]) {
      const response = await mock("/v1/auth/login", post(body));

      expect(response.status).toBe(401);
      expect((await response.json()).error.code).toBe("invalid_credentials");
    }
  });

  it("выдаёт recovery code только при регистрации, затем позволяет снова войти", async () => {
    const mock = createAuthMock();
    const created = await (
      await mock("/v1/auth/register", post(registration))
    ).json();

    expect(isRegisterResponse(created)).toBe(true);
    expect(
      (await (await mock("/v1/auth/me")).json()).recovery_code,
    ).toBeUndefined();

    await mock("/v1/auth/logout", {
      method: "POST",
      headers: { [CSRF_HEADER_NAME]: created.csrf_token },
    });

    const response = await mock("/v1/auth/login", post(registration));

    expect(response.status).toBe(200);
    expect((await response.json()).user.id).toBe(created.user.id);
  });

  it("отклоняет занятый email и закрытую регистрацию", async () => {
    const duplicate = await createAuthMock()(
      "/v1/auth/register",
      post({ ...registration, email: MOCK_EMAIL }),
    );

    expect(duplicate.status).toBe(409);
    expect((await duplicate.json()).error.code).toBe("email_taken");

    const closed = await createAuthMock(false)(
      "/v1/auth/register",
      post(registration),
    );

    expect(closed.status).toBe(403);
    expect((await closed.json()).error.code).toBe("registration_closed");
  });

  it.each([
    ["short", "too_short"],
    ["a".repeat(129), "too_long"],
  ])("проверяет длину пароля: %s", async (password, reason) => {
    const response = await createAuthMock()(
      "/v1/auth/register",
      post({ ...registration, password }),
    );

    expect(response.status).toBe(422);
    expect((await response.json()).error.details.reason).toBe(reason);
  });

  it("не завершает сессию при неверном CSRF, завершает при правильном", async () => {
    const mock = createAuthMock();
    const auth = await (await mock("/v1/auth/login", post(credentials))).json();

    expect((await mock("/v1/auth/logout", { method: "POST" })).status).toBe(
      403,
    );
    expect((await mock("/v1/auth/me")).status).toBe(200);

    expect(
      (
        await mock("/v1/auth/logout", {
          method: "POST",
          headers: { [CSRF_HEADER_NAME]: auth.csrf_token },
        })
      ).status,
    ).toBe(204);

    expect(readCsrfToken()).toBeNull();
    expect((await mock("/v1/auth/me")).status).toBe(401);
  });

  it("сбрасывает пароль один раз, отзывает сессию и не входит автоматически", async () => {
    const mock = createAuthMock();

    await mock("/v1/auth/login", post(credentials));

    const body = post({
      token: MOCK_RESET_TOKEN,
      new_password: "another-long-demo-password",
    });

    const reset = await mock("/v1/auth/password/set", body);

    expect(isRecoveryCodeResponse(await reset.json())).toBe(true);
    expect((await mock("/v1/auth/me")).status).toBe(401);
    expect((await mock("/v1/auth/password/set", body)).status).toBe(400);
    expect((await mock("/v1/auth/login", post(credentials))).status).toBe(401);

    expect(
      (
        await mock(
          "/v1/auth/login",
          post({ ...credentials, password: "another-long-demo-password" }),
        )
      ).status,
    ).toBe(200);
  });

  it("не принимает отменённый запрос и не создаёт сессию", async () => {
    const mock = createAuthMock();
    const controller = new AbortController();

    controller.abort();

    await expect(
      mock("/v1/auth/login", {
        ...post(credentials),
        signal: controller.signal,
      }),
    ).rejects.toMatchObject({ name: "AbortError" });

    expect((await mock("/v1/auth/me")).status).toBe(401);
  });

  it("новый экземпляр не сохраняет аккаунты из предыдущего", async () => {
    await createAuthMock()("/v1/auth/register", post(registration));

    const response = await createAuthMock()(
      "/v1/auth/login",
      post(registration),
    );

    expect(response.status).toBe(401);
  });
});

describe("Mock аккаунта Alpha", () => {
  async function account() {
    const mock = createAuthMock();
    await mock("/v1/auth/login", post(credentials));
    const options = (body?: unknown, method = "POST") => ({
      method,
      headers: { [CSRF_HEADER_NAME]: readCsrfToken()! },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    return { mock, options };
  }
  it("обновляет профиль и возвращает текущую сессию", async () => {
    const { mock, options } = await account();
    const user = await (
      await mock(
        "/v1/users/me",
        options({ display_name: "Новое имя" }, "PATCH"),
      )
    ).json();
    expect(user.display_name).toBe("Новое имя");
    expect((await (await mock("/v1/auth/me")).json()).user.display_name).toBe(
      "Новое имя",
    );
    const list = await (await mock("/v1/auth/sessions")).json();
    expect(list.items).toHaveLength(1);
    expect(list.items[0].current).toBe(true);
  });
  it("неверный текущий пароль не завершает сессию, успешная смена сохраняет её", async () => {
    const { mock, options } = await account();
    const bad = await mock(
      "/v1/auth/password/change",
      options({
        current_password: "bad",
        new_password: "different safe password",
      }),
    );
    expect((await bad.json()).error.code).toBe("invalid_credentials");
    expect((await mock("/v1/auth/me")).status).toBe(200);
    const changed = await mock(
      "/v1/auth/password/change",
      options({
        current_password: MOCK_PASSWORD,
        new_password: "different safe password",
      }),
    );
    expect(changed.status).toBe(204);
    expect((await mock("/v1/auth/me")).status).toBe(200);
    await mock("/v1/auth/logout-all", options());
    expect((await mock("/v1/auth/login", post(credentials))).status).toBe(401);
    expect(
      (
        await mock(
          "/v1/auth/login",
          post({ ...credentials, password: "different safe password" }),
        )
      ).status,
    ).toBe(200);
  });
  it("новый код подтверждается паролем и CSRF", async () => {
    const { mock, options } = await account();
    expect(
      (await mock("/v1/auth/recovery-code", post({ password: MOCK_PASSWORD })))
        .status,
    ).toBe(403);
    const response = await mock(
      "/v1/auth/recovery-code",
      options({ password: MOCK_PASSWORD }),
    );
    expect(isRecoveryCodeResponse(await response.json())).toBe(true);
    expect((await mock("/v1/auth/me")).status).toBe(200);
  });
  it("отзыв текущей сессии очищает mock-авторизацию", async () => {
    const { mock, options } = await account();
    const list = await (await mock("/v1/auth/sessions")).json();
    expect(
      (
        await mock(
          `/v1/auth/sessions/${list.items[0].id}`,
          options(undefined, "DELETE"),
        )
      ).status,
    ).toBe(204);
    expect((await mock("/v1/auth/me")).status).toBe(401);
  });
});

it("после удаления демо-аккаунта вход и старый токен сброса недействительны", async () => {
  const mock = createAuthMock();
  const auth = await (await mock("/v1/auth/login", post(credentials))).json();
  const remove = (password: string) =>
    mock("/v1/users/me", {
      method: "DELETE",
      headers: { [CSRF_HEADER_NAME]: auth.csrf_token },
      body: JSON.stringify({ password }),
    });
  expect((await remove("incorrect")).status).toBe(401);
  expect((await mock("/v1/auth/me")).status).toBe(200);
  expect((await remove(MOCK_PASSWORD)).status).toBe(204);
  expect((await mock("/v1/auth/me")).status).toBe(401);
  expect((await mock("/v1/auth/login", post(credentials))).status).toBe(401);
  const reset = await mock(
    "/v1/auth/password/set",
    post({ token: MOCK_RESET_TOKEN, new_password: MOCK_PASSWORD }),
  );
  expect((await reset.json()).error.code).toBe("invalid_or_expired_token");
});
