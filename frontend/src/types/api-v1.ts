import type { components, operations } from "./api.gen";

// Короткие имена для типов нового API. Поля здесь не описываем вручную:
// их единственный источник — OpenAPI и сгенерированный api.gen.ts.
type Schemas = components["schemas"];

// Пользователь и личное пространство.
export type User = Schemas["User"];
export type Workspace = Schemas["Workspace"];

// Список пространств описан прямо в ответе операции, без отдельной схемы.
export type WorkspaceListResponse =
  operations["listWorkspaces"]["responses"][200]["content"]["application/json"];

// Регистрация, вход и восстановление доступа.
export type RegisterRequest = Schemas["RegisterRequest"];
export type RegisterResponse = Schemas["RegisterResponse"];
export type LoginRequest = Schemas["LoginRequest"];
export type AuthResponse = Schemas["AuthResponse"];
export type TokenPasswordRequest = Schemas["TokenPasswordRequest"];
export type RecoveryCodeResponse = Schemas["RecoveryCodeResponse"];

// Общий конверт ошибок и служебные ответы.
export type ErrorResponse = Schemas["ErrorResponse"];
export type Health = Schemas["Health"];
export type Ready = Schemas["Ready"];
