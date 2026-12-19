import { InvitePage } from "./pages/workspaces/InvitePage";
import { CreateWorkspacePage } from "./pages/workspaces/CreateWorkspacePage";
import { WorkspaceSettingsPage } from "./pages/workspaces/WorkspaceSettingsPage";
import { AccountPage } from "./pages/account/AccountPage";
import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { RequireAuth } from "./auth/AuthGuards";
import { RequireWorkspace } from "./workspaces/WorkspaceBoundary";
import { AuthLayout } from "./pages/auth/AuthLayout";
import { AuthPage } from "./pages/auth/AuthPage";
import { ChatsPage } from "./pages/chats/ChatsPage";
import { LibraryPage } from "./pages/library/LibraryPage";
import { SetPasswordPage } from "./pages/auth/SetPasswordPage";

function NotFoundPage() {
  const navigate = useNavigate();

  return (
    <AuthLayout>
      <section className="fd-auth-result" aria-labelledby="not-found-title">
        <h2 id="not-found-title">Страница не найдена</h2>
        <p>Проверьте адрес или перейдите на главную.</p>

        <button
          type="button"
          className="fd-auth-submit"
          onClick={() => navigate("/", { replace: true })}
        >
          На главную
        </button>
      </section>
    </AuthLayout>
  );
}

// Router и AuthProvider подключаются один раз в main.tsx.
// Тесты используют это же дерево с MemoryRouter.
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/login" replace />} />
      <Route path="/login" element={<AuthPage mode="login" />} />
      <Route path="/register" element={<AuthPage mode="register" />} />
      <Route path="/set-password" element={<SetPasswordPage />} />

      <Route path="/invite" element={<InvitePage />} />
      <Route path="/account" element={<AccountPage />} />
      <Route element={<RequireAuth />}>
        <Route path="/workspaces/new" element={<CreateWorkspacePage />} />
        <Route path="/w/:workspaceId" element={<RequireWorkspace />}>
          <Route path="library" element={<LibraryPage />} />
          <Route path="settings" element={<WorkspaceSettingsPage />} />
          <Route path="chats" element={<ChatsPage />} />
          <Route path="chats/:chatId" element={<ChatsPage />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
