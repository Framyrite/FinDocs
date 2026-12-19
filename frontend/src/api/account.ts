import { request, requestEmpty } from "./client";
import { isUser, isRecoveryCodeResponse } from "./validators-v1";
import type {
  User,
  UserPatch,
  SessionList,
  PasswordChangeRequest,
  PasswordConfirm,
  RecoveryCodeResponse,
} from "../types/api-v1";

function isSessions(value: unknown): value is SessionList {
  if (
    !value ||
    typeof value !== "object" ||
    !("items" in value) ||
    !Array.isArray(value.items) ||
    value.items.length > 50
  )
    return false;
  const ids = new Set<string>();
  let current = 0;
  return value.items.every((item: unknown) => {
    if (!item || typeof item !== "object") return false;
    const session = item as Record<string, unknown>;
    if (
      typeof session.id !== "string" ||
      !session.id.trim() ||
      ids.has(session.id) ||
      typeof session.current !== "boolean" ||
      ![session.created_at, session.last_seen_at, session.expires_at].every(
        (date) => typeof date === "string" && Number.isFinite(Date.parse(date)),
      ) ||
      !(
        session.user_agent === null ||
        (typeof session.user_agent === "string" &&
          Array.from(session.user_agent).length <= 256)
      )
    )
      return false;
    ids.add(session.id);
    if (session.current) current++;
    return current <= 1;
  });
}

const json = (
  body: object,
  signal?: AbortSignal,
  method = "POST",
): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
  signal,
});

// Пароли передаются только в JSON, ID сессии — только в контрактном пути.
// Автоматических повторов изменяющих операций здесь нет.
export const accountApi = {
  deleteMe: (password: string, signal?: AbortSignal) =>
    requestEmpty("/v1/users/me", json({ password }, signal, "DELETE")),
  updateMe: (data: UserPatch, signal?: AbortSignal) =>
    request<User>(
      "/v1/users/me",
      json({ display_name: data.display_name }, signal, "PATCH"),
      isUser,
    ),
  listSessions: (signal?: AbortSignal) =>
    request<SessionList>("/v1/auth/sessions", { signal }, isSessions),
  revokeSession: (id: string, signal?: AbortSignal) =>
    requestEmpty(`/v1/auth/sessions/${encodeURIComponent(id)}`, {
      method: "DELETE",
      signal,
    }),
  logoutAll: (signal?: AbortSignal) =>
    requestEmpty("/v1/auth/logout-all", { method: "POST", signal }),
  changePassword: (data: PasswordChangeRequest, signal?: AbortSignal) =>
    requestEmpty(
      "/v1/auth/password/change",
      json(
        {
          current_password: data.current_password,
          new_password: data.new_password,
        },
        signal,
      ),
    ),
  regenerateRecoveryCode: (data: PasswordConfirm, signal?: AbortSignal) =>
    request<RecoveryCodeResponse>(
      "/v1/auth/recovery-code",
      json({ password: data.password }, signal),
      isRecoveryCodeResponse,
    ),
};
