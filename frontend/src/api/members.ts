import type { Member, MemberList, MemberPatch } from "../types/api-v1";
import { request, requestEmpty } from "./client";
import { isMember, isMemberList } from "./validators-v1";

const path = (workspaceId: string) =>
  `/v1/workspaces/${encodeURIComponent(workspaceId)}`;
export const membersApi = {
  listMembers(workspaceId: string, signal?: AbortSignal): Promise<MemberList> {
    return request<MemberList>(
      `${path(workspaceId)}/members`,
      { signal },
      isMemberList,
    );
  },
  changeMemberRole(
    workspaceId: string,
    userId: string,
    data: MemberPatch,
    signal?: AbortSignal,
  ): Promise<Member> {
    return request<Member>(
      `${path(workspaceId)}/members/${encodeURIComponent(userId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: data.role }),
        signal,
      },
      (value): value is Member => isMember(value) && value.user.id === userId,
    );
  },
  removeMember(
    workspaceId: string,
    userId: string,
    signal?: AbortSignal,
  ): Promise<void> {
    return requestEmpty(
      `${path(workspaceId)}/members/${encodeURIComponent(userId)}`,
      { method: "DELETE", signal },
    );
  },
  leaveWorkspace(workspaceId: string, signal?: AbortSignal): Promise<void> {
    return requestEmpty(`${path(workspaceId)}/leave`, {
      method: "POST",
      signal,
    });
  },
};
