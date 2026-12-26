import type { components } from "../types/api.gen";
import type {
  Document,
  DocumentListParams,
  DocumentPage,
} from "../types/api-v1";
import { request, requestFile } from "./client";
import type { DownloadedFile } from "./download";
import { isDocument, isDocumentPage } from "./validators-v1";

// Cursor остаётся непрозрачным. Передаём только контрактные фильтры.
function documentsQuery(params: DocumentListParams): string {
  const query = new URLSearchParams();

  const keys = [
    "format",
    "folder_id",
    "limit",
    "cursor",
    "q",
    "status",
    "created_from",
    "created_to",
    "sort",
    "order",
  ] as const;

  for (const key of keys) {
    const value = params[key];
    if (value !== undefined) query.set(key, String(value));
  }

  return query.size ? `?${query}` : "";
}

function documentsPath(workspaceId: string): string {
  return `/v1/workspaces/${encodeURIComponent(workspaceId)}/documents`;
}

// Помимо структуры проверяем принадлежность ответа запрошенному пространству.
function isWorkspaceDocument(
  value: unknown,
  workspaceId: string,
  documentId?: string,
): value is Document {
  return (
    isDocument(value) &&
    value.workspace_id === workspaceId &&
    (documentId === undefined || value.id === documentId)
  );
}

export const documentsApi = {
  listDocuments(
    workspaceId: string,
    params: DocumentListParams = {},
    signal?: AbortSignal,
  ): Promise<DocumentPage> {
    return request<DocumentPage>(
      `${documentsPath(workspaceId)}${documentsQuery(params)}`,
      { signal },
      (value): value is DocumentPage =>
        isDocumentPage(value) &&
        value.items.every((item) => item.workspace_id === workspaceId),
    );
  },

  // Этот же метод используется polling для uploaded/processing.
  getDocument(
    workspaceId: string,
    documentId: string,
    signal?: AbortSignal,
  ): Promise<Document> {
    return request<Document>(
      `${documentsPath(workspaceId)}/${encodeURIComponent(documentId)}`,
      { signal },
      (value): value is Document =>
        isWorkspaceDocument(value, workspaceId, documentId),
    );
  },

  uploadDocument(
    workspaceId: string,
    file: File,
    signal?: AbortSignal,
    folderId?: string,
  ): Promise<Document> {
    const body = new FormData();
    if (folderId) body.append("folder_id", folderId);
    body.append("file", file);

    // Для корня поле folder_id отсутствует.
    // Content-Type с boundary устанавливает браузер; CSRF — общий клиент.
    // HTTP 202 означает принятие файла, а не завершение обработки.
    return request<Document>(
      documentsPath(workspaceId),
      { method: "POST", body, signal },
      (value): value is Document => isWorkspaceDocument(value, workspaceId),
    );
  },

  updateDocument(
    workspace: string,
    id: string,
    data: components["schemas"]["DocumentPatch"],
    signal?: AbortSignal,
  ) {
    return request<Document>(
      `${documentsPath(workspace)}/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
        signal,
      },
      (value): value is Document => isWorkspaceDocument(value, workspace, id),
    );
  },
  reprocessDocument(workspace: string, id: string, signal?: AbortSignal) {
    return request<Document>(
      `${documentsPath(workspace)}/${encodeURIComponent(id)}/reprocess`,
      { method: "POST", signal },
      (value): value is Document => isWorkspaceDocument(value, workspace, id),
    );
  },
  getOriginal(
    workspaceId: string,
    documentId: string,
    signal?: AbortSignal,
  ): Promise<DownloadedFile> {
    return requestFile(
      `${documentsPath(workspaceId)}/${encodeURIComponent(documentId)}/original`,
      {
        signal,
        headers: { Accept: "application/octet-stream" },
      },
    );
  },

  // Решение об удалении и подтверждение — в UI; права повторно проверяет сервер.
  deleteDocument(
    workspaceId: string,
    documentId: string,
    signal?: AbortSignal,
  ): Promise<void> {
    return request<void>(
      `${documentsPath(workspaceId)}/${encodeURIComponent(documentId)}`,
      { method: "DELETE", signal },
    );
  },
};
