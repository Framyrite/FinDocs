import type {
  AuthResponse,
  RecoveryCodeResponse,
  RegisterResponse,
  User,
  Workspace,
  WorkspaceListResponse,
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

function isIntegerAtLeast(value: unknown, minimum: number): value is number {
  return (
    typeof value === "number" && Number.isSafeInteger(value) && value >= minimum
  );
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

// Проверяем состояние, роль и квоты до передачи данных интерфейсу.
// Некорректный ответ не должен превращаться в разрешения по умолчанию.
export function isWorkspace(value: unknown): value is Workspace {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.name) &&
    (value.kind === "personal" || value.kind === "shared") &&
    (value.status === "active" ||
      value.status === "archived" ||
      value.status === "pending_deletion") &&
    (value.my_role === "owner" ||
      value.my_role === "editor" ||
      value.my_role === "viewer") &&
    isIntegerAtLeast(value.member_count, 1) &&
    isRecord(value.usage) &&
    isIntegerAtLeast(value.usage.document_count, 0) &&
    isIntegerAtLeast(value.usage.document_limit, 1) &&
    isIntegerAtLeast(value.usage.storage_bytes, 0) &&
    isIntegerAtLeast(value.usage.storage_limit_bytes, 1) &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isNullableString(value.archived_at) &&
    isNullableString(value.delete_after) &&
    isIntegerAtLeast(value.version, 1)
  );
}

export function isWorkspaceListResponse(
  value: unknown,
): value is WorkspaceListResponse {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isWorkspace)
  );
}
