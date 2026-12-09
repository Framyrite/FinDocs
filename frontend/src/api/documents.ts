import type {
  Document,
  DocumentListParams,
  DocumentPage,
} from "../types/api-v1";
import { request, requestFile } from "./client";
import type { DownloadedFile } from "./download";
import { isDocument, isDocumentPage } from "./validators-v1";

// Непрозрачный cursor передаём без разбора. Явный список параметров
// не пропускает folder_id и другие поля будущих инкрементов.
function documentsQuery(params: DocumentListParams): string {
  const query = new URLSearchParams({ format: "txt" });

  const keys = [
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

  return query.toString();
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
      `${documentsPath(workspaceId)}?${documentsQuery(params)}`,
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
  ): Promise<Document> {
    const body = new FormData();
    body.append("file", file);

    // Один POST — один файл. folder_id в Alpha не отправляем.
    // Content-Type с boundary устанавливает браузер; CSRF — общий клиент.
    // HTTP 202 означает принятие файла, а не завершение обработки.
    return request<Document>(
      documentsPath(workspaceId),
      { method: "POST", body, signal },
      (value): value is Document => isWorkspaceDocument(value, workspaceId),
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
