import { useState } from "react";
import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { getApiErrorMessage } from "./api/errors";
import { useAuth } from "./auth/auth-context";
import { RequireAuth, RequirePersonalWorkspace } from "./auth/AuthGuards";
import { AuthLayout } from "./pages/auth/AuthLayout";
import { AuthPage } from "./pages/auth/AuthPage";
import { SetPasswordPage } from "./pages/auth/SetPasswordPage";
import { LibraryPage } from "./pages/library/LibraryPage";

// Временный экран чатов до подключения workspace API в F3.
// Старый App не монтируем: он обращается к API MVP 1 без workspace.
function SignedInPage() {
  const { session, logout, isSubmitting } = useAuth();
  const navigate = useNavigate();
  const [error, setError] = useState("");

  async function signOut() {
    setError("");

    try {
      await logout();
      navigate("/login", { replace: true });
    } catch (failure) {
      if (failure instanceof Error && failure.name === "AbortError") return;

      setError(
        getApiErrorMessage(failure, "Не удалось выйти. Попробуйте ещё раз."),
      );
    }
  }

  return (
    <AuthLayout>
      <section className="fd-auth-result" aria-labelledby="signed-in-title">
        <h2 id="signed-in-title">Вы вошли в FinDocs</h2>

        <p>{session?.user.display_name}</p>
        <p>{session?.user.email}</p>

        {error && <p role="alert">{error}</p>}

        <button
          type="button"
          className="fd-auth-submit"
          disabled={isSubmitting}
          onClick={() => void signOut()}
        >
          {isSubmitting ? "Выходим…" : "Выйти"}
        </button>
      </section>
    </AuthLayout>
  );
}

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

      <Route element={<RequireAuth />}>
        <Route path="/w/:workspaceId" element={<RequirePersonalWorkspace />}>
          <Route path="library" element={<LibraryPage />} />
          <Route path="chats/:chatId" element={<SignedInPage />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
