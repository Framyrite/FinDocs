import type {
  AuthResponse,
  LoginRequest,
  RecoveryCodeResponse,
  RegisterRequest,
  RegisterResponse,
  TokenPasswordRequest,
} from "../types/api-v1";
import { request } from "./client";
import {
  isAuthResponse,
  isRecoveryCodeResponse,
  isRegisterResponse,
} from "./validators-v1";

// Пароли и токен сброса передаются только в JSON-теле запроса.
// Сигнал позволяет отменить запрос при уходе со страницы или выходе.
function jsonPost(body: unknown, signal?: AbortSignal): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  };
}

export const authApi = {
  register(
    data: RegisterRequest,
    signal?: AbortSignal,
  ): Promise<RegisterResponse> {
    return request<RegisterResponse>(
      "/v1/auth/register",
      jsonPost(data, signal),
      isRegisterResponse,
    );
  },

  login(data: LoginRequest, signal?: AbortSignal): Promise<AuthResponse> {
    return request<AuthResponse>(
      "/v1/auth/login",
      jsonPost(data, signal),
      isAuthResponse,
    );
  },

  getMe(signal?: AbortSignal): Promise<AuthResponse> {
    return request<AuthResponse>("/v1/auth/me", { signal }, isAuthResponse);
  },

  logout(signal?: AbortSignal): Promise<void> {
    return request<void>("/v1/auth/logout", { method: "POST", signal });
  },

  setPasswordWithToken(
    data: TokenPasswordRequest,
    signal?: AbortSignal,
  ): Promise<RecoveryCodeResponse> {
    return request<RecoveryCodeResponse>(
      "/v1/auth/password/set",
      jsonPost(data, signal),
      isRecoveryCodeResponse,
    );
  },
};
