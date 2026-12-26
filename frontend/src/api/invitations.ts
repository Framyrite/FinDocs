import type {
  InvitationList,
  InvitationCreate,
  InvitationCreated,
  InvitationPreview,
  InvitationTokenRequest,
  Workspace,
} from "../types/api-v1";
import { request, requestEmpty } from "./client";
import {
  isInvitationList,
  isInvitationCreated,
  isInvitationPreview,
  isWorkspace,
} from "./validators-v1";
const path = (workspaceId: string) =>
  `/v1/workspaces/${encodeURIComponent(workspaceId)}/invitations`;

// Токен передаётся только в JSON. Cookie и CSRF обрабатывает общий клиент.
export const invitationsApi = {
  listInvitations(
    workspaceId: string,
    signal?: AbortSignal,
  ): Promise<InvitationList> {
    return request<InvitationList>(
      path(workspaceId),
      { signal },
      isInvitationList,
    );
  },
  createInvitation(
    workspaceId: string,
    data: InvitationCreate,
    signal?: AbortSignal,
  ): Promise<InvitationCreated> {
    return request<InvitationCreated>(
      path(workspaceId),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          role: data.role,
          ...(data.expires_in_days === undefined
            ? {}
            : { expires_in_days: data.expires_in_days }),
        }),
        signal,
      },
      isInvitationCreated,
    );
  },
  revokeInvitation(
    workspaceId: string,
    invitationId: string,
    signal?: AbortSignal,
  ): Promise<void> {
    return requestEmpty(
      `${path(workspaceId)}/${encodeURIComponent(invitationId)}`,
      { method: "DELETE", signal },
    );
  },
  lookupInvitation(
    data: InvitationTokenRequest,
    signal?: AbortSignal,
  ): Promise<InvitationPreview> {
    return request<InvitationPreview>(
      "/v1/invitations/lookup",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: data.token }),
        signal,
      },
      isInvitationPreview,
    );
  },
  acceptInvitation(
    data: InvitationTokenRequest,
    signal?: AbortSignal,
  ): Promise<Workspace> {
    return request<Workspace>(
      "/v1/invitations/accept",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: data.token }),
        signal,
      },
      isWorkspace,
    );
  },
};
