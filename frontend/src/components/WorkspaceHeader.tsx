import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { chatsApi } from "../api/chats";
import { getApiErrorMessage } from "../api/errors";
import { useAuth } from "../auth/auth-context";
import { getPersonalLibraryPath } from "../auth/auth-navigation";
import { useChatList } from "../hooks/useChatList";
import type { ChatFilters } from "../hooks/useChatList";
import brandMark from "../assets/logo.png";
import { Icon } from "./Icon";
import "./workspace-header.css";

export function WorkspaceHeader({
  workspaceId,
  sessionSignal,
  tab,
  canRead,
  canWrite,
}: {
  workspaceId: string;
  sessionSignal: AbortSignal;
  tab: "library" | "chats" | "account";
  canRead: boolean;
  canWrite: boolean;
}) {
  const { logout, isSubmitting } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  const [openAt, setOpenAt] = useState<string | null>(null);
  const [filters, setFilters] = useState<ChatFilters>({ status: "active" });
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);

  const open = openAt === location.key && canRead && !sessionSignal.aborted;
  const list = useChatList(open ? workspaceId : null, filters, sessionSignal);

  const panel = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const active = useRef<{
    controller: AbortController;
    busy: boolean;
  } | null>(null);

  useEffect(() => {
    const context = { controller: new AbortController(), busy: false };
    active.current = context;

    const abort = () => context.controller.abort();
    sessionSignal.addEventListener("abort", abort, { once: true });
    if (sessionSignal.aborted) abort();

    return () => {
      sessionSignal.removeEventListener("abort", abort);
      abort();
      if (active.current === context) active.current = null;
    };
  }, [workspaceId, sessionSignal]);

  useEffect(() => {
    if (!open) return;

    const outside = (event: PointerEvent) => {
      if (
        event.target instanceof Node &&
        !panel.current?.contains(event.target)
      )
        setOpenAt(null);
    };

    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpenAt(null);
        toggle.current?.focus();
      }
    };

    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);

    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  async function create() {
    const context = active.current;

    if (
      !context ||
      context.busy ||
      context.controller.signal.aborted ||
      !canWrite
    )
      return;

    context.busy = true;
    setCreating(true);
    setError("");

    try {
      // Заголовок и title_source выбирает сервер.
      const chat = await chatsApi.createChat(
        workspaceId,
        {},
        context.controller.signal,
      );

      if (active.current !== context || context.controller.signal.aborted)
        return;

      setOpenAt(null);
      navigate(
        `/w/${encodeURIComponent(workspaceId)}/chats/${encodeURIComponent(chat.id)}`,
      );
    } catch (failure) {
      if (active.current === context && !context.controller.signal.aborted)
        setError(
          getApiErrorMessage(
            failure,
            "Не удалось создать чат. Попробуйте снова.",
          ),
        );
    } finally {
      context.busy = false;
      if (active.current === context && !context.controller.signal.aborted)
        setCreating(false);
    }
  }

  async function signOut() {
    setError("");

    try {
      await logout();
    } catch (failure) {
      if (!sessionSignal.aborted)
        setError(
          getApiErrorMessage(failure, "Не удалось выйти. Попробуйте снова."),
        );
    }
  }

  return (
    <header className="app-header workspace-header">
      <Link
        className="brand"
        to={getPersonalLibraryPath(workspaceId)}
        aria-label="FinDocs — библиотека"
      >
        <img className="brand-symbol" src={brandMark} alt="" />
        <span className="brand-copy">
          <span className="brand-wordmark">
            <span className="brand-fin">Fin</span>
            <span className="brand-docs">Docs</span>
          </span>
          <span className="brand-tagline">
            FinDocs · Учитесь с опорой на факты
          </span>
        </span>
      </Link>

      <nav className="main-nav" aria-label="Основная навигация">
        <Link
          className={`nav-tab ${tab === "library" ? "nav-tab--active" : ""}`}
          aria-current={tab === "library" ? "page" : undefined}
          to={getPersonalLibraryPath(workspaceId)}
        >
          <Icon name="files" size={18} /> Мои документы
        </Link>

        <div className="workspace-chat-nav" ref={panel}>
          <button
            type="button"
            ref={toggle}
            disabled={!canRead || sessionSignal.aborted}
            className={`nav-tab ${tab === "chats" ? "nav-tab--active" : ""} ${open ? "workspace-chat-nav--open" : ""}`}
            aria-expanded={open}
            aria-controls="workspace-chat-list"
            onClick={() => setOpenAt(open ? null : location.key)}
          >
            <Icon name="message-dots" size={18} /> Чаты
          </button>

          {open && (
            <section
              id="workspace-chat-list"
              className="workspace-chat-list"
              aria-label="Список чатов"
            >
              <button
                type="button"
                className="upload-button"
                disabled={!canWrite || creating}
                onClick={() => void create()}
              >
                <Icon name="plus" size={18} />
                {creating ? "Создаём…" : "Новый чат"}
              </button>

              <label>
                Статус чатов
                <select
                  value={filters.status ?? "active"}
                  onChange={(event) =>
                    setFilters((previous) => ({
                      ...previous,
                      status: event.target.value as "active" | "archived",
                    }))
                  }
                >
                  <option value="active">Активные</option>
                  <option value="archived">В архиве</option>
                </select>
              </label>

              <form
                onSubmit={(event) => {
                  event.preventDefault();

                  if (Array.from(query.trim()).length > 100) {
                    setError("Поиск — до 100 символов.");
                    return;
                  }

                  setError("");
                  setFilters((previous) => ({
                    ...previous,
                    q: query.trim() || undefined,
                  }));
                }}
              >
                <label>
                  Поиск чатов
                  <input
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </label>
                <button type="submit" className="upload-cancel-button">
                  Найти
                </button>
              </form>

              {error && (
                <p role="alert" className="workspace-header-error">
                  {error}
                </p>
              )}

              {list.isLoading ? (
                <p role="status">Загружаем чаты…</p>
              ) : list.error ? (
                <div role="alert">
                  <p>{list.error}</p>
                  <button
                    type="button"
                    className="upload-cancel-button"
                    onClick={list.reload}
                  >
                    Повторить
                  </button>
                </div>
              ) : (
                <>
                  {list.chats.length === 0 ? (
                    <p>Чаты не найдены.</p>
                  ) : (
                    <ul>
                      {list.chats.map((chat) => (
                        <li key={chat.id}>
                          <Link
                            to={`/w/${encodeURIComponent(workspaceId)}/chats/${encodeURIComponent(chat.id)}`}
                            onClick={() => setOpenAt(null)}
                          >
                            {chat.title}
                          </Link>
                        </li>
                      ))}
                    </ul>
                  )}

                  {list.loadMoreError && (
                    <p role="alert">{list.loadMoreError}</p>
                  )}

                  {list.hasMore && (
                    <button
                      type="button"
                      className="upload-cancel-button"
                      disabled={list.isLoadingMore}
                      onClick={() => void list.loadMore()}
                    >
                      {list.isLoadingMore ? "Загружаем…" : "Показать ещё"}
                    </button>
                  )}
                </>
              )}
            </section>
          )}
        </div>
        <Link
          to="/account"
          className={`nav-tab ${tab === "account" ? "nav-tab--active" : ""}`}
          aria-current={tab === "account" ? "page" : undefined}
        >
          Аккаунт
        </Link>
      </nav>

      <button
        type="button"
        className="upload-cancel-button library-signout"
        disabled={isSubmitting}
        onClick={() => void signOut()}
      >
        {isSubmitting ? "Выходим…" : "Выйти"}
      </button>

      {error && !open && !sessionSignal.aborted && (
        <p role="alert" className="workspace-header-error">
          {error}
        </p>
      )}
    </header>
  );
}
