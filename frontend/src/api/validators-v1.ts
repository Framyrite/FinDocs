import type {
  AuthResponse,
  RecoveryCodeResponse,
  RegisterResponse,
  User,
} from "../types/api-v1";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

// Проверяем обязательные поля и их типы.
// Семантическую проверку UUID, email и дат оставляем backend.
export function isUser(value: unknown): value is User {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    typeof value.email === "string" &&
    typeof value.display_name === "string" &&
    typeof value.created_at === "string"
  );
}

export function isAuthResponse(value: unknown): value is AuthResponse {
  return (
    isRecord(value) &&
    isUser(value.user) &&
    isNonEmptyString(value.personal_workspace_id) &&
    isNonEmptyString(value.session_expires_at) &&
    isNonEmptyString(value.csrf_token)
  );
}

// Формат одноразового кода взят из схемы RecoveryCode в OpenAPI.
function isRecoveryCode(value: unknown): value is string {
  return (
    typeof value === "string" && /^[A-Z2-9]{4}(-[A-Z2-9]{4}){4}$/.test(value)
  );
}

export function isRegisterResponse(value: unknown): value is RegisterResponse {
  return (
    isRecord(value) &&
    isRecoveryCode(value.recovery_code) &&
    isAuthResponse(value)
  );
}

export function isRecoveryCodeResponse(
  value: unknown,
): value is RecoveryCodeResponse {
  return isRecord(value) && isRecoveryCode(value.recovery_code);
}
