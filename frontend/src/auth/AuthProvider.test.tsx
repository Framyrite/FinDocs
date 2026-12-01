import { StrictMode } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import authFixture from "../../../qa/contracts/fixtures/auth_response.json";
import { authApi } from "../api/auth";
import { notifySessionExpired } from "../api/session-events";
import { AuthProvider } from "./AuthProvider";
import { useAuth } from "./auth-context";

vi.mock("../api/auth", () => ({
  authApi: {
    getMe: vi.fn(),
  },
}));

afterEach(cleanup);

function Probe() {
  const { status, session } = useAuth();

  return <p>{status === "authenticated" ? session?.user.email : status}</p>;
}

it("Provider работает в StrictMode и обновляет потребителей после потери сессии", async () => {
  vi.mocked(authApi.getMe).mockResolvedValue({
    ...authFixture,
    session_expires_at: new Date(Date.now() + 60_000).toISOString(),
  });

  render(
    <StrictMode>
      <AuthProvider>
        <Probe />
      </AuthProvider>
    </StrictMode>,
  );

  expect(await screen.findByText(authFixture.user.email)).toBeInTheDocument();

  // Первая проверка отменяется при повторном запуске эффекта в StrictMode.
  expect(vi.mocked(authApi.getMe).mock.calls[0][0]?.aborted).toBe(true);

  act(() => notifySessionExpired());

  expect(screen.getByText("anonymous")).toBeInTheDocument();
  expect(screen.queryByText(authFixture.user.email)).not.toBeInTheDocument();
});
