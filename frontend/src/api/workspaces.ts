import type { Workspace, WorkspaceListResponse } from "../types/api-v1";
import { request } from "./client";
import { isWorkspace, isWorkspaceListResponse } from "./validators-v1";

// Общий клиент отправляет cookie-сессию и обрабатывает ошибки API.
// Сигнал позволяет отменить запрос при выходе или смене пользователя.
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
      `/v1/workspaces/${encodeURIComponent(workspaceId)}`,
      { signal },
      isWorkspace,
    );
  },
};
