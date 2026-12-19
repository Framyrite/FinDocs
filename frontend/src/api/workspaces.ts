import type {
  Workspace,
  WorkspaceListResponse,
  WorkspaceCreate,
  WorkspacePatch,
  WorkspaceDeleteConfirm,
  WorkspaceVersionRequest,
  TransferOwnershipRequest,
} from "../types/api-v1";
import { request } from "./client";
import { isWorkspace, isWorkspaceListResponse } from "./validators-v1";

function workspacePath(workspaceId: string): string {
  return `/v1/workspaces/${encodeURIComponent(workspaceId)}`;
}

// Ресурс с корректной структурой, но другим ID нельзя передавать текущему экрану.
function isRequestedWorkspace(
  value: unknown,
  workspaceId: string,
): value is Workspace {
  return isWorkspace(value) && value.id === workspaceId;
}

function changeState(
  workspaceId: string,
  action: "archive" | "unarchive" | "restore",
  data: WorkspaceVersionRequest,
  signal?: AbortSignal,
): Promise<Workspace> {
  return request<Workspace>(
    `${workspacePath(workspaceId)}/${action}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: data.version }),
      signal,
    },
    (value): value is Workspace => isRequestedWorkspace(value, workspaceId),
  );
}

// Cookie, CSRF, отмена и ошибки обрабатываются общим клиентом.
// Разрешения определяет сервер. Конфликт версии не повторяем автоматически.
export const workspacesApi = {
  listWorkspaces(signal?: AbortSignal): Promise<WorkspaceListResponse> {
    return request<WorkspaceListResponse>(
      "/v1/workspaces",
      { signal },
      isWorkspaceListResponse,
    );
  },

  getWorkspace(workspaceId: string, signal?: AbortSignal): Promise<Workspace> {
    return request<Workspace>(
      workspacePath(workspaceId),
      { signal },
      (value): value is Workspace => isRequestedWorkspace(value, workspaceId),
    );
  },

  createWorkspace(
    data: WorkspaceCreate,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return request<Workspace>(
      "/v1/workspaces",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: data.name }),
        signal,
      },
      isWorkspace,
    );
  },

  updateWorkspace(
    workspaceId: string,
    data: WorkspacePatch,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return request<Workspace>(
      workspacePath(workspaceId),
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: data.version, name: data.name }),
        signal,
      },
      (value): value is Workspace => isRequestedWorkspace(value, workspaceId),
    );
  },

  deleteWorkspace(
    workspaceId: string,
    data: WorkspaceDeleteConfirm,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    // DELETE возвращает 202 с pending_deletion, а не пустой 204.
    return request<Workspace>(
      workspacePath(workspaceId),
      {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          version: data.version,
          confirm_name: data.confirm_name,
        }),
        signal,
      },
      (value): value is Workspace => isRequestedWorkspace(value, workspaceId),
    );
  },

  archiveWorkspace(
    workspaceId: string,
    data: WorkspaceVersionRequest,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return changeState(workspaceId, "archive", data, signal);
  },

  unarchiveWorkspace(
    workspaceId: string,
    data: WorkspaceVersionRequest,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return changeState(workspaceId, "unarchive", data, signal);
  },

  restoreWorkspace(
    workspaceId: string,
    data: WorkspaceVersionRequest,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return changeState(workspaceId, "restore", data, signal);
  },

  transferOwnership(
    workspaceId: string,
    data: TransferOwnershipRequest,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return request<Workspace>(
      `${workspacePath(workspaceId)}/transfer-ownership`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          version: data.version,
          new_owner_id: data.new_owner_id,
          password: data.password,
        }),
        signal,
      },
      (value): value is Workspace => isRequestedWorkspace(value, workspaceId),
    );
  },
};
