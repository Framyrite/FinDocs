vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
import { foldersApi } from "../../api/folders";
import { StrictMode } from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import workspaceFixture from "../../../../qa/contracts/fixtures/workspace.json";
import { AuthProvider } from "../../auth/AuthProvider";
import { AppRoutes } from "../../AppRoutes";
import { authApi } from "../../api/auth";
import { invitationsApi } from "../../api/invitations";
import { workspacesApi } from "../../api/workspaces";
import { documentsApi } from "../../api/documents";
import { ApiRequestError } from "../../api/errors";
import { notifySessionExpired } from "../../api/session-events";
import {
  clearPendingInvitation,
  readPendingInvitation,
  rememberPendingInvitation,
} from "../../workspaces/pending-invitation";
import type { InvitationPreview } from "../../types/api-v1";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), login: vi.fn(), logout: vi.fn() },
}));
vi.mock("../../api/config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
vi.mock("../../api/invitations", () => ({
  invitationsApi: { lookupInvitation: vi.fn(), acceptInvitation: vi.fn() },
}));
vi.mock("../../api/workspaces", () => ({
  workspacesApi: { listWorkspaces: vi.fn(), getWorkspace: vi.fn() },
}));
vi.mock("../../api/documents", () => ({
  documentsApi: { listDocuments: vi.fn() },
}));
const token = "a".repeat(43);
const preview: InvitationPreview = {
  workspace_name: "Совместная учёба",
  role: "editor",
  expires_at: "2027-01-01T10:00:00Z",
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function mount(strict = false) {
  const router = createMemoryRouter([{ path: "*", element: <AppRoutes /> }], {
    initialEntries: ["/invite"],
  });
  const tree = (
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  );
  render(strict ? <StrictMode>{tree}</StrictMode> : tree);
  return { router, user: userEvent.setup() };
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
  clearPendingInvitation();
  sessionStorage.clear();
  localStorage.clear();
  window.history.replaceState({}, "", `/invite#token=${token}`);
  vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
  vi.mocked(authApi.login).mockResolvedValue(authFixture);
  vi.mocked(authApi.logout).mockResolvedValue();
  vi.mocked(invitationsApi.lookupInvitation).mockResolvedValue(preview);
  vi.mocked(invitationsApi.acceptInvitation).mockResolvedValue(
    workspaceFixture,
  );
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspaceFixture);
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [],
    next_cursor: null,
    total: 0,
  });
});
afterEach(() => {
  cleanup();
  clearPendingInvitation();
  window.history.replaceState({}, "", "/");
});
it("читает fragment, сразу очищает адрес и не принимает приглашение автоматически", async () => {
  const { user, router } = mount();
  await screen.findByText("«Совместная учёба»");
  expect(window.location.hash).toBe("");
  expect(invitationsApi.lookupInvitation).toHaveBeenCalledWith(
    { token },
    expect.any(AbortSignal),
  );
  expect(invitationsApi.acceptInvitation).not.toHaveBeenCalled();
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
  await user.click(screen.getByRole("button", { name: "Принять приглашение" }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(
      `/w/${workspaceFixture.id}/library`,
    ),
  );
  expect(invitationsApi.acceptInvitation).toHaveBeenCalledWith(
    { token },
    expect.any(AbortSignal),
  );
  expect(readPendingInvitation()).toBe("");
});
it("StrictMode не теряет fragment и не принимает приглашение дважды", async () => {
  const { user } = mount(true);
  await screen.findByText("«Совместная учёба»");
  await user.click(screen.getByRole("button", { name: "Принять приглашение" }));
  await waitFor(() =>
    expect(invitationsApi.acceptInvitation).toHaveBeenCalledTimes(1),
  );
});
it("гость сохраняет временный токен, входит и возвращается к явному подтверждению", async () => {
  vi.mocked(authApi.getMe).mockRejectedValue(
    new ApiRequestError(401, "unauthenticated"),
  );
  const { user, router } = mount();
  await screen.findByRole("button", { name: "Войти" });
  expect(router.state.location.state).toEqual({ returnTo: "/invite" });
  expect(readPendingInvitation()).toBe(token);
  expect(window.location.hash).toBe("");
  expect(invitationsApi.lookupInvitation).not.toHaveBeenCalled();
  await user.type(screen.getByLabelText("Почта"), "guest@example.com");
  await user.type(screen.getByLabelText("Пароль"), "guest-password");
  await user.click(screen.getByRole("button", { name: "Войти" }));
  await screen.findByText("«Совместная учёба»");
  expect(router.state.location.pathname).toBe("/invite");
  expect(invitationsApi.acceptInvitation).not.toHaveBeenCalled();
});
it.each([
  "/invite?token=secret",
  "/invite#wrong=secret",
  "/invite#token=short",
])("не принимает неконтрактный источник токена: %s", async (path) => {
  window.history.replaceState({}, "", path);
  mount();
  await screen.findByRole("heading", { name: "Приглашение недействительно" });
  expect(invitationsApi.lookupInvitation).not.toHaveBeenCalled();
  expect(window.location.hash).toBe("");
});
it("отмена очищает временный токен и возвращает в личную библиотеку", async () => {
  rememberPendingInvitation(token);
  const { user, router } = mount();
  await screen.findByText("«Совместная учёба»");
  await user.click(screen.getByRole("button", { name: "Отмена" }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(
      `/w/${workspaceFixture.id}/library`,
    ),
  );
  expect(readPendingInvitation()).toBe("");
});
it.each(["lookup", "accept"])(
  "404 при %s очищает токен без различения истёкшего/отозванного/использованного",
  async (operation) => {
    const error = new ApiRequestError(404, "not found", undefined, {
      code: "invitation_not_found",
    });
    rememberPendingInvitation(token);
    if (operation === "lookup")
      vi.mocked(invitationsApi.lookupInvitation).mockRejectedValueOnce(error);
    else
      vi.mocked(invitationsApi.acceptInvitation).mockRejectedValueOnce(error);
    const { user } = mount();
    if (operation === "accept") {
      await screen.findByText("«Совместная учёба»");
      await user.click(
        screen.getByRole("button", { name: "Принять приглашение" }),
      );
    }
    await screen.findByRole("heading", { name: "Приглашение недействительно" });
    expect(readPendingInvitation()).toBe("");
  },
);
it.each(["already_member", "member_limit_reached"])(
  "409 %s не имитирует вступление и не повторяет POST",
  async (code) => {
    vi.mocked(invitationsApi.acceptInvitation).mockRejectedValueOnce(
      new ApiRequestError(409, "conflict", undefined, { code }),
    );
    const { user, router } = mount();
    await screen.findByText("«Совместная учёба»");
    await user.click(
      screen.getByRole("button", { name: "Принять приглашение" }),
    );
    await screen.findByRole("alert");
    expect(router.state.location.pathname).toBe("/invite");
    expect(invitationsApi.acceptInvitation).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("button", { name: "Принять приглашение" }),
    ).toBeDisabled();
  },
);
it("429 при проверке приглашения оставляет одну кнопку повтора", async () => {
  vi.mocked(invitationsApi.lookupInvitation).mockRejectedValueOnce(
    new ApiRequestError(429, "too many", undefined, {
      code: "too_many_requests",
    }),
  );
  const { user } = mount();
  await screen.findByRole("alert");
  const retry = screen.getByRole("button", {
    name: /^(Повторить|Проверить ещё раз)$/,
  });
  expect(invitationsApi.lookupInvitation).toHaveBeenCalledTimes(1);
  await user.click(retry);
  await screen.findByText("«Совместная учёба»");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(invitationsApi.lookupInvitation).toHaveBeenCalledTimes(2);
  expect(invitationsApi.acceptInvitation).not.toHaveBeenCalled();
});
it("429 не запускает polling; ручная перепроверка снимает ошибку операции", async () => {
  vi.mocked(invitationsApi.acceptInvitation).mockRejectedValueOnce(
    new ApiRequestError(429, "too many", undefined, {
      code: "too_many_requests",
      retryAfterSeconds: 30,
    }),
  );
  const { user } = mount();
  await screen.findByText("«Совместная учёба»");
  await user.click(screen.getByRole("button", { name: "Принять приглашение" }));
  await screen.findByRole("alert");
  expect(invitationsApi.lookupInvitation).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Проверить ещё раз" }));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Принять приглашение" }),
    ).toBeEnabled(),
  );
  expect(invitationsApi.lookupInvitation).toHaveBeenCalledTimes(2);
});
it("истечение сессии очищает приглашение и не сохраняет его снова как гостевое", async () => {
  rememberPendingInvitation(token);
  mount();
  await screen.findByText("«Совместная учёба»");
  act(() => notifySessionExpired());
  await screen.findByRole("heading", { name: "Приглашение недействительно" });
  expect(readPendingInvitation()).toBe("");
  expect(screen.queryByText("«Совместная учёба»")).not.toBeInTheDocument();
});
it("поздний lookup после ухода не возвращает имя пространства на экран", async () => {
  const pending = deferred<InvitationPreview>();
  vi.mocked(invitationsApi.lookupInvitation).mockReturnValueOnce(
    pending.promise,
  );
  const { user } = mount();
  await screen.findByRole("button", { name: "Отмена" });
  const signal = vi.mocked(invitationsApi.lookupInvitation).mock.calls[0][1];
  await user.click(screen.getByRole("button", { name: "Отмена" }));
  await screen.findByRole("button", { name: "Загрузить документ" });
  expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve(preview));
  expect(screen.queryByText("«Совместная учёба»")).not.toBeInTheDocument();
});
