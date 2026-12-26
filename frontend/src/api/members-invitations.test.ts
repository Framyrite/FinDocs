import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";
import { membersApi } from "./members";
import { invitationsApi } from "./invitations";
import { ApiCsrfError, ApiNetworkError, ApiResponseError } from "./errors";

vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const workspaceId = workspaceFixture.id;
const userId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const invitationId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const token = "one-time-invitation-token";
const user = { id: userId, display_name: "Участник", deleted: false };
const member = {
  user,
  email: "member@example.com",
  role: "viewer",
  joined_at: "2026-12-01T10:00:00Z",
};
const invitation = {
  id: invitationId,
  role: "editor",
  status: "pending",
  invited_by: user,
  created_at: "2026-12-01T10:00:00Z",
  expires_at: "2026-12-08T10:00:00Z",
};
const preview = {
  workspace_name: "Совместная работа",
  role: "editor",
  expires_at: invitation.expires_at,
};
const base = `/api/v1/workspaces/${workspaceId}`;
const operations = [
  {
    name: "участники",
    url: `${base}/members`,
    method: "GET",
    status: 200,
    result: { items: [member] },
    body: undefined,
    call: (signal?: AbortSignal) => membersApi.listMembers(workspaceId, signal),
  },
  {
    name: "смена роли",
    url: `${base}/members/${userId}`,
    method: "PATCH",
    status: 200,
    result: { ...member, role: "editor" },
    body: { role: "editor" },
    call: (signal?: AbortSignal) =>
      membersApi.changeMemberRole(
        workspaceId,
        userId,
        { role: "editor" },
        signal,
      ),
  },
  {
    name: "исключение",
    url: `${base}/members/${userId}`,
    method: "DELETE",
    status: 204,
    result: undefined,
    body: undefined,
    call: (signal?: AbortSignal) =>
      membersApi.removeMember(workspaceId, userId, signal),
  },
  {
    name: "выход",
    url: `${base}/leave`,
    method: "POST",
    status: 204,
    result: undefined,
    body: undefined,
    call: (signal?: AbortSignal) =>
      membersApi.leaveWorkspace(workspaceId, signal),
  },
  {
    name: "список приглашений",
    url: `${base}/invitations`,
    method: "GET",
    status: 200,
    result: { items: [invitation] },
    body: undefined,
    call: (signal?: AbortSignal) =>
      invitationsApi.listInvitations(workspaceId, signal),
  },
  {
    name: "выпуск приглашения",
    url: `${base}/invitations`,
    method: "POST",
    status: 201,
    result: {
      ...invitation,
      invite_url: `https://findocs.example/invite#token=${token}`,
    },
    body: { role: "viewer", expires_in_days: 3 },
    call: (signal?: AbortSignal) =>
      invitationsApi.createInvitation(
        workspaceId,
        { role: "viewer", expires_in_days: 3 },
        signal,
      ),
  },
  {
    name: "отзыв",
    url: `${base}/invitations/${invitationId}`,
    method: "DELETE",
    status: 204,
    result: undefined,
    body: undefined,
    call: (signal?: AbortSignal) =>
      invitationsApi.revokeInvitation(workspaceId, invitationId, signal),
  },
  {
    name: "предпросмотр",
    url: "/api/v1/invitations/lookup",
    method: "POST",
    status: 200,
    result: preview,
    body: { token },
    call: (signal?: AbortSignal) =>
      invitationsApi.lookupInvitation({ token }, signal),
  },
  {
    name: "принятие",
    url: "/api/v1/invitations/accept",
    method: "POST",
    status: 200,
    result: workspaceFixture,
    body: { token },
    call: (signal?: AbortSignal) =>
      invitationsApi.acceptInvitation({ token }, signal),
  },
];
function reply(body: unknown, status = 200) {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "findocs_csrf=csrf-test; path=/";
});
afterEach(() => {
  document.cookie = "findocs_csrf=; Max-Age=0; path=/";
  vi.unstubAllGlobals();
});
describe.each(operations)("Участники и приглашения: $name", (operation) => {
  it("передаёт контрактный запрос с отменой и cookie; токен находится только в JSON", async () => {
    const controller = new AbortController();
    fetchMock.mockResolvedValueOnce(reply(operation.result, operation.status));
    await expect(operation.call(controller.signal)).resolves.toEqual(
      operation.result,
    );
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe(operation.url);
    expect(options).toMatchObject({
      signal: controller.signal,
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    expect(options?.method || "GET").toBe(operation.method);
    expect(options?.body).toBe(
      operation.body === undefined ? undefined : JSON.stringify(operation.body),
    );
    const headers = new Headers(options?.headers);
    expect(headers.get("X-CSRF-Token")).toBe(
      operation.method === "GET" ? null : "csrf-test",
    );
    expect(String(url)).not.toContain(token);
    expect([...headers.values()].join(" ")).not.toContain(token);
  });
  it("не подменяет сетевую ошибку локальным успехом и не повторяет операцию", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(operation.call()).rejects.toBeInstanceOf(ApiNetworkError);
    expect(fetchMock).toHaveBeenCalledOnce();
  });
  it("не принимает повреждённый или неожиданный успешный ответ", async () => {
    fetchMock.mockResolvedValueOnce(reply({ items: null }));
    await expect(operation.call()).rejects.toBeInstanceOf(ApiResponseError);
  });
});
it.each(operations.filter((o) => o.method !== "GET"))(
  "$name: без CSRF запрос не отправляется",
  async (operation) => {
    document.cookie = "findocs_csrf=; Max-Age=0; path=/";
    await expect(operation.call()).rejects.toBeInstanceOf(ApiCsrfError);
    expect(fetchMock).not.toHaveBeenCalled();
  },
);
it.each([
  [404, "invitation_not_found"],
  [409, "already_member"],
  [409, "member_limit_reached"],
  [429, "too_many_requests"],
] as const)(
  "принятие сохраняет HTTP %s / %s без автоматического повтора",
  async (status, code) => {
    fetchMock.mockResolvedValueOnce(
      reply(
        {
          error: {
            code,
            message: "Не удалось принять приглашение.",
            details: {},
            request_id: "test-request",
          },
        },
        status,
      ),
    );
    await expect(
      invitationsApi.acceptInvitation({ token }),
    ).rejects.toMatchObject({ status, code });
    expect(fetchMock).toHaveBeenCalledOnce();
  },
);
it("смена роли не принимает другого участника", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({ ...member, user: { ...user, id: invitationId } }),
  );
  await expect(
    membersApi.changeMemberRole(workspaceId, userId, { role: "editor" }),
  ).rejects.toBeInstanceOf(ApiResponseError);
});
it("серверный срок по умолчанию не заменяется клиентским", async () => {
  fetchMock.mockResolvedValueOnce(
    reply(
      {
        ...invitation,
        invite_url: "https://findocs.example/invite#token=test",
      },
      201,
    ),
  );
  await invitationsApi.createInvitation(workspaceId, { role: "viewer" });
  expect(fetchMock.mock.calls[0][1]?.body).toBe(
    JSON.stringify({ role: "viewer" }),
  );
});
it.each([
  { ...member, user: null },
  { ...member, role: "administrator" },
  { ...member, email: null },
])("не принимает повреждённого участника %#", async (value) => {
  fetchMock.mockResolvedValueOnce(reply({ items: [value] }));
  await expect(membersApi.listMembers(workspaceId)).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});
it.each([
  { ...invitation, status: {} },
  { ...invitation, invited_by: {} },
  { ...invitation, role: "owner" },
])("не принимает повреждённое приглашение %#", async (value) => {
  fetchMock.mockResolvedValueOnce(reply({ items: [value] }));
  await expect(
    invitationsApi.listInvitations(workspaceId),
  ).rejects.toBeInstanceOf(ApiResponseError);
});
it("поддерживает приглашение удалённого автора без персональных данных", async () => {
  fetchMock.mockResolvedValueOnce(
    reply({ items: [{ ...invitation, invited_by: null }] }),
  );
  await expect(
    invitationsApi.listInvitations(workspaceId),
  ).resolves.toMatchObject({ items: [{ invited_by: null }] });
});
it("код приглашения не сохраняется в постоянном хранилище", async () => {
  const local = vi.spyOn(Storage.prototype, "setItem");
  fetchMock.mockResolvedValueOnce(reply(preview));
  await invitationsApi.lookupInvitation({ token });
  expect(local).not.toHaveBeenCalled();
  local.mockRestore();
});
