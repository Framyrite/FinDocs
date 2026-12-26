import { useEffect } from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useParams,
} from "react-router-dom";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import { authApi } from "../api/auth";
import { ApiNetworkError, ApiRequestError } from "../api/errors";
import { notifySessionExpired } from "../api/session-events";
import { AuthProvider } from "./AuthProvider";
import { RequireAuth } from "./AuthGuards";
import { RequireWorkspace } from "../workspaces/WorkspaceBoundary";
import { workspacesApi } from "../api/workspaces";
import workspaceFixture from "../../../qa/contracts/fixtures/workspace.json";

vi.mock("../api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
  },
}));

vi.mock("../api/workspaces", () => ({
  workspacesApi: { listWorkspaces: vi.fn(), getWorkspace: vi.fn() },
}));

const openedWorkspace = vi.fn();
const workspaceId = authFixture.personal_workspace_id;
const library = `/w/${workspaceId}/library`;
const chat = `/w/${workspaceId}/chats/44444444-4444-4444-8444-444444444444`;

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspaceFixture);

  vi.mocked(authApi.getMe).mockResolvedValue({
    ...authFixture,
    session_expires_at: new Date(Date.now() + 60_000).toISOString(),
  });
});

afterEach(cleanup);

function LoginProbe() {
  const location = useLocation();

  return (
    <>
      <h1>Вход</h1>
      <pre data-testid="return-state">{JSON.stringify(location.state)}</pre>
    </>
  );
}

function LibraryProbe() {
  const { workspaceId: current } = useParams();

  useEffect(() => {
    openedWorkspace(current);
  }, [current]);

  return <p>Личная библиотека</p>;
}

function renderRoutes(entry: string) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginProbe />} />

          <Route element={<RequireAuth />}>
            <Route path="/w/:workspaceId" element={<RequireWorkspace />}>
              <Route path="library" element={<LibraryProbe />} />
              <Route path="chats/:chatId" element={<p>Приватный чат</p>} />
            </Route>
          </Route>
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("Защита маршрутов", () => {
  it("до завершения проверки сессии не открывает приватные компоненты", () => {
    vi.mocked(authApi.getMe).mockReturnValue(new Promise(() => {}));

    renderRoutes(library);

    expect(screen.getByRole("status")).toHaveTextContent("Проверяем сессию");
    expect(openedWorkspace).not.toHaveBeenCalled();
  });

  it("направляет гостя на вход, сохраняя только pathname", async () => {
    vi.mocked(authApi.getMe).mockRejectedValue(
      new ApiRequestError(401, "unauthenticated"),
    );

    renderRoutes(`${chat}?question=private#token=secret`);

    expect(
      await screen.findByRole("heading", { name: "Вход" }),
    ).toBeInTheDocument();

    expect(JSON.parse(screen.getByTestId("return-state").textContent!)).toEqual(
      { returnTo: chat },
    );

    expect(screen.queryByText("Приватный чат")).not.toBeInTheDocument();
  });

  it("при сетевой ошибке позволяет повторить проверку", async () => {
    vi.mocked(authApi.getMe).mockRejectedValueOnce(
      new ApiNetworkError(new TypeError()),
    );

    renderRoutes(library);

    const retry = await screen.findByRole("button", { name: "Повторить" });
    await userEvent.click(retry);

    expect(await screen.findByText("Личная библиотека")).toBeInTheDocument();
    expect(authApi.getMe).toHaveBeenCalledTimes(2);
  });

  it("до открытия содержимого заменяет недоступный workspace доступным личным", async () => {
    renderRoutes("/w/33333333-3333-4333-8333-333333333333/library");

    expect(await screen.findByText("Личная библиотека")).toBeInTheDocument();
    await waitFor(() => {
      expect(openedWorkspace).toHaveBeenCalledTimes(1);
      expect(openedWorkspace).toHaveBeenCalledWith(workspaceId);
    });
  });

  it("после потери сессии убирает приватный экран и открывает вход", async () => {
    renderRoutes(library);

    await screen.findByText("Личная библиотека");

    act(() => notifySessionExpired());

    expect(
      await screen.findByRole("heading", { name: "Вход" }),
    ).toBeInTheDocument();

    expect(screen.queryByText("Личная библиотека")).not.toBeInTheDocument();
  });
});
