vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
import { foldersApi } from "../../api/folders";
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import workspaceFixture from "../../../../qa/contracts/fixtures/workspace.json";
import { AuthProvider } from "../../auth/AuthProvider";
import { AppRoutes } from "../../AppRoutes";
import { authApi } from "../../api/auth";
import { workspacesApi } from "../../api/workspaces";
import { membersApi } from "../../api/members";
import { invitationsApi } from "../../api/invitations";
import { documentsApi } from "../../api/documents";
import { ApiRequestError } from "../../api/errors";
import type { Member, Workspace, InvitationCreated } from "../../types/api-v1";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), logout: vi.fn() },
}));
vi.mock("../../api/config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
vi.mock("../../api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn(),
    getWorkspace: vi.fn(),
    createWorkspace: vi.fn(),
    updateWorkspace: vi.fn(),
    archiveWorkspace: vi.fn(),
    unarchiveWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
    restoreWorkspace: vi.fn(),
    transferOwnership: vi.fn(),
  },
}));
vi.mock("../../api/members", () => ({
  membersApi: {
    listMembers: vi.fn(),
    changeMemberRole: vi.fn(),
    removeMember: vi.fn(),
    leaveWorkspace: vi.fn(),
  },
}));
vi.mock("../../api/invitations", () => ({
  invitationsApi: {
    listInvitations: vi.fn(),
    createInvitation: vi.fn(),
    revokeInvitation: vi.fn(),
  },
}));
vi.mock("../../api/documents", () => ({
  documentsApi: { listDocuments: vi.fn() },
}));
const teamId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const readerId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const settingsPath = `/w/${teamId}/settings`;
let workspace: Workspace;
const owner: Member = {
  user: { id: authFixture.user.id, display_name: "Анна", deleted: false },
  email: authFixture.user.email,
  role: "owner",
  joined_at: "2026-12-01T10:00:00Z",
};
const reader: Member = {
  user: { id: readerId, display_name: "Максим", deleted: false },
  email: "max@example.com",
  role: "viewer",
  joined_at: owner.joined_at,
};
const invitation: InvitationCreated = {
  id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
  role: "viewer",
  status: "pending",
  invited_by: owner.user,
  created_at: owner.joined_at,
  expires_at: "2027-01-01T10:00:00Z",
  invite_url: `https://findocs.example/invite#token=${"a".repeat(43)}`,
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function mount(path = settingsPath) {
  const router = createMemoryRouter([{ path: "*", element: <AppRoutes /> }], {
    initialEntries: [path],
  });
  render(
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>,
  );
  return { router, user: userEvent.setup() };
}
async function loaded() {
  await screen.findByRole("heading", { name: "Настройки пространства" });
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
  workspace = {
    ...workspaceFixture,
    id: teamId,
    name: "Общие лекции",
    kind: "shared",
    my_role: "owner",
    member_count: 2,
    version: 7,
  };
  vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
  vi.mocked(workspacesApi.listWorkspaces).mockImplementation(async () => ({
    items: [workspaceFixture, workspace],
  }));
  vi.mocked(workspacesApi.getWorkspace).mockImplementation(async (id) =>
    id === teamId ? workspace : workspaceFixture,
  );
  vi.mocked(membersApi.listMembers).mockResolvedValue({
    items: [owner, reader],
  });
  vi.mocked(invitationsApi.listInvitations).mockResolvedValue({ items: [] });
  vi.mocked(invitationsApi.createInvitation).mockResolvedValue(invitation);
  vi.mocked(membersApi.changeMemberRole).mockResolvedValue({
    ...reader,
    role: "editor",
  });
  vi.mocked(membersApi.removeMember).mockResolvedValue();
  vi.mocked(membersApi.leaveWorkspace).mockResolvedValue();
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [],
    next_cursor: null,
    total: 0,
  });
});
afterEach(cleanup);
it("создаёт общее пространство с trimmed именем и открывает подтверждённый ресурс", async () => {
  vi.mocked(workspacesApi.createWorkspace).mockResolvedValue(workspace);
  const { user, router } = mount("/workspaces/new");
  const input = await screen.findByLabelText("Название пространства");
  await user.type(input, "  Команда  ");
  await user.click(
    screen.getByRole("button", { name: "Создать пространство" }),
  );
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/w/${teamId}/library`),
  );
  expect(workspacesApi.createWorkspace).toHaveBeenCalledWith(
    { name: "Команда" },
    expect.any(AbortSignal),
  );
});
it("не создаёт пространство с пустым именем", async () => {
  const { user } = mount("/workspaces/new");
  await user.type(await screen.findByLabelText("Название пространства"), "   ");
  await user.click(
    screen.getByRole("button", { name: "Создать пространство" }),
  );
  expect(screen.getByRole("alert")).toHaveTextContent("от 1 до 100");
  expect(workspacesApi.createWorkspace).not.toHaveBeenCalled();
});
it("удаление требует точного confirm_name и отправляет актуальную version", async () => {
  vi.mocked(workspacesApi.deleteWorkspace).mockImplementation(
    async () =>
      (workspace = {
        ...workspace,
        status: "pending_deletion",
        delete_after: "2027-01-01T10:00:00Z",
        version: 8,
      }),
  );
  const { user } = mount();
  await loaded();
  await user.click(
    screen.getByRole("button", { name: "Удалить пространство" }),
  );
  const dialog = screen.getByRole("dialog");
  const input = within(dialog).getByRole("textbox");
  await user.type(input, "Общие лекции ");
  await user.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  expect(workspacesApi.deleteWorkspace).not.toHaveBeenCalled();
  expect(within(dialog).getByRole("alert")).toHaveTextContent(
    "точное название",
  );
  await user.clear(input);
  await user.type(input, workspace.name);
  await user.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
  expect(workspacesApi.deleteWorkspace).toHaveBeenCalledWith(
    teamId,
    { version: 7, confirm_name: "Общие лекции" },
    expect.any(AbortSignal),
  );
  expect(screen.getByText(/Содержимое недоступно/)).toBeInTheDocument();
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();
});
it("version_conflict обновляет метаданные, но не повторяет изменение без подтверждения", async () => {
  vi.mocked(workspacesApi.updateWorkspace)
    .mockImplementationOnce(async () => {
      workspace = { ...workspace, version: 8 };
      throw new ApiRequestError(409, "conflict", undefined, {
        code: "version_conflict",
      });
    })
    .mockImplementationOnce(
      async () => (workspace = { ...workspace, name: "Новое имя", version: 9 }),
    );
  const { user } = mount();
  await loaded();
  await user.click(screen.getByRole("button", { name: "Переименовать" }));
  const dialog = screen.getByRole("dialog");
  const input = within(dialog).getByRole("textbox");
  await user.clear(input);
  await user.type(input, "Новое имя");
  await user.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  await within(dialog).findByText(/Данные изменились/);
  expect(workspacesApi.updateWorkspace).toHaveBeenCalledTimes(1);
  expect(input).toHaveValue("Новое имя");
  await user.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  await waitFor(() =>
    expect(workspacesApi.updateWorkspace).toHaveBeenCalledTimes(2),
  );
  expect(vi.mocked(workspacesApi.updateWorkspace).mock.calls[1][1]).toEqual({
    version: 8,
    name: "Новое имя",
  });
});
it.each(["viewer", "editor"] as const)(
  "%s видит участников, но не owner-операции; выход требует подтверждения",
  async (role) => {
    workspace = { ...workspace, my_role: role };
    const { user, router } = mount();
    await loaded();
    await screen.findByText("max@example.com");
    expect(
      screen.queryByRole("button", { name: "Переименовать" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Передать владение" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Приглашения" }),
    ).not.toBeInTheDocument();
    expect(invitationsApi.listInvitations).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole("button", { name: "Выйти из пространства" }),
    );
    expect(membersApi.leaveWorkspace).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toHaveTextContent("не вернутся");
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Подтвердить",
      }),
    );
    await waitFor(() =>
      expect(router.state.location.pathname).toBe(
        `/w/${workspaceFixture.id}/library`,
      ),
    );
  },
);
it("личное пространство не предлагает архив, приглашения, передачу и отдельное удаление", async () => {
  mount(`/w/${workspaceFixture.id}/settings`);
  await loaded();
  expect(
    screen.queryByRole("button", { name: "Удалить пространство" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Архивировать" }),
  ).not.toBeInTheDocument();
  expect(membersApi.listMembers).not.toHaveBeenCalled();
  expect(invitationsApi.listInvitations).not.toHaveBeenCalled();
});
it("pending_deletion показывает срок и восстановление, без запросов содержимого/участников", async () => {
  workspace = {
    ...workspace,
    status: "pending_deletion",
    delete_after: "2027-01-01T10:00:00Z",
  };
  vi.mocked(workspacesApi.restoreWorkspace).mockImplementation(
    async () =>
      (workspace = {
        ...workspace,
        status: "active",
        delete_after: null,
        version: 8,
      }),
  );
  const { user } = mount();
  await loaded();
  expect(membersApi.listMembers).not.toHaveBeenCalled();
  expect(invitationsApi.listInvitations).not.toHaveBeenCalled();
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();
  await user.click(
    screen.getByRole("button", { name: "Восстановить пространство" }),
  );
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Подтвердить",
    }),
  );
  await screen.findByRole("heading", { name: "Участники" });
  expect(workspacesApi.restoreWorkspace).toHaveBeenCalledWith(
    teamId,
    { version: 7 },
    expect.any(AbortSignal),
  );
});
it("после срока удаления восстановление не предлагается", async () => {
  workspace = {
    ...workspace,
    status: "pending_deletion",
    delete_after: "2020-01-01T10:00:00Z",
  };
  mount();
  await loaded();
  expect(screen.getByText(/Срок восстановления истёк/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Восстановить пространство" }),
  ).not.toBeInTheDocument();
});
it("архив сохраняет управление участниками, но не предлагает переименование и новые приглашения", async () => {
  workspace = { ...workspace, status: "archived" };
  mount();
  await loaded();
  await screen.findByText("max@example.com");
  expect(
    screen.getByRole("button", { name: "Передать владение" }),
  ).toBeEnabled();
  expect(
    screen.getByRole("button", { name: /Исключить Максим/ }),
  ).toBeEnabled();
  expect(screen.getByRole("button", { name: "Разархивировать" })).toBeEnabled();
  expect(
    screen.queryByRole("button", { name: "Переименовать" }),
  ).not.toBeInTheDocument();
  expect(invitationsApi.listInvitations).not.toHaveBeenCalled();
});
it("обычная смена роли не предлагает owner", async () => {
  const { user } = mount();
  await loaded();
  const select = await screen.findByRole("combobox", { name: "Роль: Максим" });
  expect(
    within(select)
      .getAllByRole("option")
      .map((option) => option.getAttribute("value")),
  ).toEqual(["viewer", "editor"]);
  await user.selectOptions(select, "editor");
  await waitFor(() =>
    expect(membersApi.changeMemberRole).toHaveBeenCalledWith(
      teamId,
      readerId,
      { role: "editor" },
      expect.any(AbortSignal),
    ),
  );
});
it("удалённый участник не раскрывает прежние имя/почту и не доступен для передачи", async () => {
  vi.mocked(membersApi.listMembers).mockResolvedValue({
    items: [owner, { ...reader, user: { ...reader.user, deleted: true } }],
  });
  mount();
  await loaded();
  await screen.findByText("Удалённый пользователь");
  expect(screen.queryByText("max@example.com")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Передать владение" }),
  ).toBeDisabled();
});
it("передача владения читает автозаполненный пароль из DOM и отправляет version", async () => {
  vi.mocked(workspacesApi.transferOwnership).mockImplementation(
    async () => (workspace = { ...workspace, my_role: "editor", version: 8 }),
  );
  const { user } = mount();
  await loaded();
  await screen.findByText("max@example.com");
  await user.click(screen.getByRole("button", { name: "Передать владение" }));
  const dialog = screen.getByRole("dialog");
  const input = within(dialog).getByLabelText("Текущий пароль");
  if (!(input instanceof HTMLInputElement))
    throw new Error("password input missing");
  input.value = "autofilled-current-password";
  await user.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  await waitFor(() =>
    expect(workspacesApi.transferOwnership).toHaveBeenCalledWith(
      teamId,
      {
        version: 7,
        new_owner_id: readerId,
        password: "autofilled-current-password",
      },
      expect.any(AbortSignal),
    ),
  );
  expect(input.value).toBe("");
  await screen.findByRole("button", { name: "Выйти из пространства" });
});
it("выпуск приглашения защищён от навигации и показывает исходную одноразовую ссылку", async () => {
  const pending = deferred<InvitationCreated>();
  vi.mocked(invitationsApi.createInvitation).mockReturnValueOnce(
    pending.promise,
  );
  const { user, router } = mount();
  await loaded();
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Создать приглашение" }),
    ).toBeEnabled(),
  );
  await user.click(screen.getByRole("button", { name: "Создать приглашение" }));
  await user.click(screen.getByRole("button", { name: "Документы" }));
  expect(router.state.location.pathname).toBe(settingsPath);
  const requestSignal = vi.mocked(invitationsApi.createInvitation).mock
    .calls[0][2];
  expect(requestSignal?.aborted).toBe(false);
  await act(async () => pending.resolve(invitation));
  expect(await screen.findByLabelText("Ссылка-приглашение")).toHaveValue(
    invitation.invite_url,
  );
  await user.click(screen.getByRole("button", { name: "Документы" }));
  expect(router.state.location.pathname).toBe(settingsPath);
  expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain(
    invitation.invite_url,
  );
  await user.click(screen.getByRole("button", { name: "Ссылка сохранена" }));
  await user.click(screen.getByRole("button", { name: "Документы" }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/w/${teamId}/library`),
  );
});
it("поздний список участников после перехода не возвращает приватные данные", async () => {
  const pending = deferred<{ items: Member[] }>();
  vi.mocked(membersApi.listMembers).mockReturnValueOnce(pending.promise);
  const { user } = mount();
  await loaded();
  await waitFor(() => expect(membersApi.listMembers).toHaveBeenCalled());
  const requestSignal = vi.mocked(membersApi.listMembers).mock.calls[0][1];
  await user.click(screen.getByRole("button", { name: "Документы" }));
  await screen.findByRole("button", { name: "Загрузить документ" });
  expect(requestSignal?.aborted).toBe(true);
  await act(async () => pending.resolve({ items: [reader] }));
  expect(screen.queryByText("max@example.com")).not.toBeInTheDocument();
});
