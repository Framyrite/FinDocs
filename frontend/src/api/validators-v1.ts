import type {
  Member,
  MemberList,
  Invitation,
  InvitationList,
  InvitationCreated,
  InvitationPreview,
  AuthResponse,
  Document,
  DocumentPage,
  RecoveryCodeResponse,
  RegisterResponse,
  User,
  Workspace,
  WorkspaceListResponse,
  Chat,
  ChatPage,
  Message,
  MessagePage,
  Source,
  SourceDetail,
  MessageExchange,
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

function isDocumentWarning(value: unknown): boolean {
  if (!isRecord(value)) return false;

  if (value.code === "pages_without_text") {
    return (
      Array.isArray(value.pages) &&
      value.pages.every((page) => isIntegerAtLeast(page, 1))
    );
  }

  return (
    value.code === "content_truncated" ||
    value.code === "unsupported_elements_skipped"
  );
}

function isDocumentOperation(value: unknown): boolean {
  return (
    value === null ||
    (isRecord(value) &&
      value.kind === "reprocess" &&
      (value.state === "queued" ||
        value.state === "running" ||
        value.state === "failed") &&
      isNullableString(value.error_code) &&
      isNullableString(value.error_message))
  );
}

// Проверяем обязательные поля, в том числе вложенные данные.
// Наличие будущих форматов в контракте не включает их загрузку в Alpha.
export function isDocument(value: unknown): value is Document {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.workspace_id) &&
    isNullableString(value.folder_id) &&
    typeof value.filename === "string" &&
    value.filename.length > 0 &&
    (value.format === "txt" ||
      value.format === "pdf" ||
      value.format === "docx") &&
    (value.status === "uploaded" ||
      value.status === "processing" ||
      value.status === "ready" ||
      value.status === "error") &&
    isNullableString(value.error_code) &&
    isNullableString(value.error_message) &&
    isDocumentOperation(value.operation) &&
    Array.isArray(value.warnings) &&
    value.warnings.every(isDocumentWarning) &&
    isIntegerAtLeast(value.size_bytes, 1) &&
    (value.page_count === null || isIntegerAtLeast(value.page_count, 0)) &&
    isRecord(value.uploaded_by) &&
    isNonEmptyString(value.uploaded_by.id) &&
    typeof value.uploaded_by.display_name === "string" &&
    typeof value.uploaded_by.deleted === "boolean" &&
    typeof value.can_delete === "boolean" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isIntegerAtLeast(value.version, 1)
  );
}

export function isDocumentPage(value: unknown): value is DocumentPage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isDocument) &&
    isIntegerAtLeast(value.total, 0) &&
    isNullableString(value.next_cursor)
  );
}

// title_source и version возвращает сервер: ручной заголовок не подменяем
// локальным автозаголовком, конфликт версии не превращаем в успешное сохранение.
export function isChat(value: unknown): value is Chat {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.workspace_id) &&
    isNonEmptyString(value.title) &&
    (value.title_source === "default" ||
      value.title_source === "auto" ||
      value.title_source === "user") &&
    (value.status === "active" || value.status === "archived") &&
    typeof value.generating === "boolean" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isNullableString(value.last_message_at) &&
    isIntegerAtLeast(value.version, 1)
  );
}

export function isChatPage(value: unknown): value is ChatPage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isChat) &&
    isNullableString(value.next_cursor)
  );
}

function isIdList(value: unknown, maximum: number): boolean {
  return (
    Array.isArray(value) &&
    value.length >= 1 &&
    value.length <= maximum &&
    value.every(isNonEmptyString)
  );
}

// Это сохранённый scope вопроса. Исчезновение документа не удаляет сам вопрос.
// Чтение контрактной формы folders не добавляет выбор папок в интерфейс Alpha.
function isStoredScope(value: unknown): boolean {
  if (!isRecord(value)) return false;

  if (value.type === "workspace") return true;

  if (value.type === "documents") {
    return isIdList(value.document_ids, 100);
  }

  return (
    value.type === "folders" &&
    isIdList(value.folder_ids, 20) &&
    typeof value.include_subfolders === "boolean"
  );
}

function isTableRef(value: unknown): boolean {
  return (
    value === null ||
    (isRecord(value) &&
      isIntegerAtLeast(value.table, 1) &&
      isIntegerAtLeast(value.row, 1))
  );
}

function isLocation(value: unknown): boolean {
  if (!isRecord(value)) return false;

  if (value.kind === "txt") {
    return (
      isIntegerAtLeast(value.start_char, 0) &&
      isIntegerAtLeast(value.end_char, 1) &&
      value.end_char > value.start_char
    );
  }

  if (value.kind === "pdf") {
    return isIntegerAtLeast(value.page, 1) && isTableRef(value.table);
  }

  return (
    value.kind === "docx" &&
    (value.paragraph === null || isIntegerAtLeast(value.paragraph, 1)) &&
    Array.isArray(value.section) &&
    value.section.every((part) => typeof part === "string") &&
    isTableRef(value.table)
  );
}

// Координаты — Python code points. Проверяем числа, но не нарезаем quote в JS.
export function isSource(value: unknown): value is Source {
  return (
    isRecord(value) &&
    [
      value.id,
      value.document_id,
      value.run_id,
      value.block_id,
      value.chunk_id,
    ].every(isNonEmptyString) &&
    typeof value.filename === "string" &&
    (value.format === "txt" ||
      value.format === "pdf" ||
      value.format === "docx") &&
    isIntegerAtLeast(value.start_char, 0) &&
    isIntegerAtLeast(value.end_char, 1) &&
    value.end_char > value.start_char &&
    typeof value.quote === "string" &&
    isLocation(value.location) &&
    isRecord(value.location) &&
    value.location.kind === value.format &&
    typeof value.location_label === "string" &&
    (value.availability === "available" || value.availability === "reprocessed")
  );
}

export function isSourceDetail(value: unknown): value is SourceDetail {
  if (!isRecord(value)) return false;

  const context = value.context;

  return (
    isSource(value) &&
    (context === null ||
      (isRecord(context) &&
        typeof context.before === "string" &&
        typeof context.after === "string"))
  );
}

function isGenerationError(value: unknown): boolean {
  return (
    isRecord(value) &&
    (value.code === "llm_unavailable" ||
      value.code === "llm_timeout" ||
      value.code === "generation_interrupted" ||
      value.code === "context_changed" ||
      value.code === "internal_error") &&
    typeof value.message === "string"
  );
}

export function isMessage(value: unknown): value is Message {
  if (
    !isRecord(value) ||
    !isNonEmptyString(value.id) ||
    !isIntegerAtLeast(value.seq, 1) ||
    typeof value.content !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return false;
  }

  if (value.role === "user") {
    return (
      isNonEmptyString(value.client_message_id) &&
      isStoredScope(value.scope) &&
      typeof value.use_history === "boolean"
    );
  }

  if (
    value.role !== "assistant" ||
    !isIntegerAtLeast(value.seq, 2) ||
    !isNonEmptyString(value.reply_to_id) ||
    typeof value.redacted !== "boolean" ||
    typeof value.updated_at !== "string" ||
    !Array.isArray(value.sources) ||
    value.sources.length > 10 ||
    !value.sources.every(isSource)
  ) {
    return false;
  }

  if (value.generation_status === "completed") {
    const completed =
      value.error === null &&
      (value.status === "answered" ||
        value.status === "partial" ||
        value.status === "insufficient_info");

    // Некорректный ответ с redacted и прежним текстом/цитатами не принимаем в UI.
    return (
      completed &&
      (!value.redacted || (value.content === "" && value.sources.length === 0))
    );
  }

  // Незавершённый или failed-ответ не должен содержать прежний текст и источники.
  if (
    value.redacted ||
    value.status !== null ||
    value.content !== "" ||
    value.sources.length !== 0
  ) {
    return false;
  }

  if (value.generation_status === "pending") return value.error === null;

  return value.generation_status === "failed" && isGenerationError(value.error);
}

export function isMessagePage(value: unknown): value is MessagePage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isMessage) &&
    isNullableString(value.next_cursor)
  );
}

// Ответ POST связывает вопрос, ответ и чат.
export function isMessageExchange(value: unknown): value is MessageExchange {
  if (
    !isRecord(value) ||
    !isChat(value.chat) ||
    !isMessage(value.user_message) ||
    !isMessage(value.assistant_message)
  )
    return false;

  return (
    value.user_message.role === "user" &&
    value.assistant_message.role === "assistant" &&
    value.assistant_message.id !== value.user_message.id &&
    value.assistant_message.reply_to_id === value.user_message.id &&
    value.assistant_message.seq === value.user_message.seq + 1
  );
}

function isUserRef(value: unknown): boolean {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    typeof value.display_name === "string" &&
    typeof value.deleted === "boolean"
  );
}
function isInvitedRole(value: unknown): boolean {
  return value === "viewer" || value === "editor";
}
export function isMember(value: unknown): value is Member {
  return (
    isRecord(value) &&
    isUserRef(value.user) &&
    typeof value.email === "string" &&
    (value.role === "owner" || isInvitedRole(value.role)) &&
    typeof value.joined_at === "string"
  );
}
export function isMemberList(value: unknown): value is MemberList {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= 200 &&
    value.items.every(isMember)
  );
}
export function isInvitation(value: unknown): value is Invitation {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isInvitedRole(value.role) &&
    (value.status === "pending" ||
      value.status === "accepted" ||
      value.status === "revoked" ||
      value.status === "expired") &&
    (value.invited_by === null || isUserRef(value.invited_by)) &&
    typeof value.created_at === "string" &&
    typeof value.expires_at === "string"
  );
}
export function isInvitationList(value: unknown): value is InvitationList {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= 50 &&
    value.items.every(isInvitation)
  );
}
export function isInvitationCreated(
  value: unknown,
): value is InvitationCreated {
  return (
    isRecord(value) && isNonEmptyString(value.invite_url) && isInvitation(value)
  );
}
export function isInvitationPreview(
  value: unknown,
): value is InvitationPreview {
  return (
    isRecord(value) &&
    typeof value.workspace_name === "string" &&
    isInvitedRole(value.role) &&
    typeof value.expires_at === "string"
  );
}
