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

// Документы нового API. DTO старого MVP 1 остаются отдельно.
export type Document = Schemas["Document"];
export type DocumentPage = Schemas["DocumentPage"];
export type DocumentStatus = Schemas["DocumentStatus"];

// В Alpha используем фильтры документов без папок; формат фиксируется как TXT.
// Сами поля и допустимые значения берём из операции OpenAPI.
export type DocumentListParams = Pick<
  NonNullable<operations["listDocuments"]["parameters"]["query"]>,
  | "limit"
  | "cursor"
  | "q"
  | "status"
  | "created_from"
  | "created_to"
  | "sort"
  | "order"
>;
