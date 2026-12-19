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

// Управление пространствами Beta. Формы запросов берём из OpenAPI.
export type WorkspaceCreate = Schemas["WorkspaceCreate"];
export type WorkspacePatch = Schemas["WorkspacePatch"];
export type WorkspaceDeleteConfirm = Schemas["WorkspaceDeleteConfirm"];
export type TransferOwnershipRequest = Schemas["TransferOwnershipRequest"];
export type WorkspaceVersionRequest =
  components["requestBodies"]["VersionOnly"]["content"]["application/json"];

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

// Приватные чаты Alpha. Схемы и параметры берём из замороженного OpenAPI.
export type Chat = Schemas["Chat"];
export type ChatPage = Schemas["ChatPage"];
export type ChatCreate = Schemas["ChatCreate"];
export type ChatPatch = Schemas["ChatPatch"];

export type ChatListParams = Pick<
  NonNullable<operations["listChats"]["parameters"]["query"]>,
  "limit" | "cursor" | "status" | "q"
>;

// Серверная история и источники. Ответы MVP 1 остаются в старом types/api.ts.
export type Message = Schemas["Message"];
export type UserMessage = Schemas["UserMessage"];
export type AssistantMessage = Schemas["AssistantMessage"];
export type MessagePage = Schemas["MessagePage"];
export type Source = Schemas["Source"];
export type SourceDetail = Schemas["SourceDetail"];

export type MessageListParams = Pick<
  NonNullable<operations["listMessages"]["parameters"]["query"]>,
  "limit" | "cursor"
>;

// Исходящий Alpha scope не включает папки.
export type MessageScope =
  Schemas["WorkspaceScope"] | Schemas["DocumentsScope"];

export type MessageCreate = Omit<Schemas["MessageCreate"], "scope"> & {
  scope: MessageScope;
};

export type MessageDraft = Omit<MessageCreate, "client_message_id">;
export type MessageExchange = Schemas["MessageExchange"];

// Аккаунт Alpha: схемы и список сессий без дублирования OpenAPI.
export type UserPatch = Schemas["UserPatch"];
export type Session = Schemas["Session"];
export type PasswordChangeRequest = Schemas["PasswordChangeRequest"];
export type PasswordConfirm = Schemas["PasswordConfirm"];
export type SessionList =
  operations["listSessions"]["responses"][200]["content"]["application/json"];

// Участники и приглашения Beta; DTO задаются контрактом.
export type Member = Schemas["Member"];
export type MemberPatch = Schemas["MemberPatch"];
export type MemberList =
  operations["listMembers"]["responses"][200]["content"]["application/json"];
export type Invitation = Schemas["Invitation"];
export type InvitationCreate = Schemas["InvitationCreate"];
export type InvitationCreated = Schemas["InvitationCreated"];
export type InvitationPreview = Schemas["InvitationPreview"];
export type InvitationList =
  operations["listInvitations"]["responses"][200]["content"]["application/json"];
export type InvitationTokenRequest =
  components["requestBodies"]["InvitationToken"]["content"]["application/json"];
