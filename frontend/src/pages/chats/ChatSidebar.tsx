import { createPortal } from "react-dom";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { chatsApi } from "../../api/chats";
import { getApiErrorMessage } from "../../api/errors";
import { useChatList } from "../../hooks/useChatList";
import type { ChatFilters } from "../../hooks/useChatList";
import type { Chat } from "../../types/api-v1";
import type { ChatActionKind } from "./chat-actions";
import { Icon } from "../../components/Icon";

// Список остаётся на экране при смене разговора; фильтры и курсор не сбрасываются.
export function ChatSidebar({
  workspaceId,
  chatId,
  sessionSignal,
  canWrite,
  canDelete,
  refreshKey,
  id,
  collapsed,
  createSlot,
  currentChat,
  currentBlocked,
  actionsBusy,
  onAction,
  notice,
}: {
  workspaceId: string;
  chatId?: string;
  sessionSignal: AbortSignal;
  canWrite: boolean;
  canDelete: boolean;
  refreshKey: number;
  id: string;
  collapsed: boolean;
  createSlot: HTMLSpanElement | null;
  currentChat: Chat | null;
  currentBlocked: boolean;
  actionsBusy: boolean;
  onAction: (chat: Chat, kind: ChatActionKind) => void;
  notice: string;
}) {
  const navigate = useNavigate();
  const panel = useRef<HTMLElement>(null);
  const [filters, setFilters] = useState<ChatFilters>({ status: "active" });
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const list = useChatList(workspaceId, filters, sessionSignal);
  const { reload } = list;
  const seenRefresh = useRef(refreshKey);
  const active = useRef<{ controller: AbortController; busy: boolean } | null>(
    null,
  );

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
    if (seenRefresh.current !== refreshKey) {
      seenRefresh.current = refreshKey;
      reload();
    }
  }, [refreshKey, reload]);
  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) reload();
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [reload]);

  // Одно меню за раз; Escape и клик снаружи возвращают к списку.
  useEffect(() => {
    const outside = (event: PointerEvent) => {
      for (const menu of panel.current?.querySelectorAll<HTMLDetailsElement>(
        "details[open]",
      ) ?? []) {
        if (event.target instanceof Node && !menu.contains(event.target))
          menu.open = false;
      }
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      for (const menu of panel.current?.querySelectorAll<HTMLDetailsElement>(
        "details[open]",
      ) ?? []) {
        menu.open = false;
        menu.querySelector("summary")?.focus();
      }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, []);
  function opened(menu: HTMLDetailsElement) {
    if (!menu.open) return;
    for (const other of panel.current?.querySelectorAll<HTMLDetailsElement>(
      "details[open]",
    ) ?? [])
      if (other !== menu) other.open = false;
    menu.lastElementChild?.scrollIntoView?.({
      block: "nearest",
      inline: "nearest",
    });
  }
  function action(
    menu: HTMLDetailsElement | null,
    chat: Chat,
    kind: ChatActionKind,
  ) {
    if (menu) menu.open = false;
    onAction(chat, kind);
  }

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

      setQuery("");
      setFilters({ status: "active" });
      list.reload();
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

  const createButton = (
    <button
      type="button"
      className="chat-icon-button chat-create"
      disabled={!canWrite || creating}
      aria-label={creating ? "Создаём…" : "Новый чат"}
      title="Новый чат"
      aria-busy={creating}
      onClick={() => void create()}
    >
      <Icon name={creating ? "loader-2" : "plus"} size={22} />
    </button>
  );
  return (
    <section
      id={id}
      className="chats-sidebar"
      hidden={collapsed}
      aria-label="Список чатов"
      ref={panel}
    >
      <div className="chat-sidebar-heading">
        <h2>Чаты</h2>
        {collapsed &&
          createSlot &&
          createPortal(
            <>
              {createButton}
              {error && <span role="alert">{error}</span>}
            </>,
            createSlot,
          )}
        {!collapsed && createButton}
      </div>
      <div className="chat-sidebar-content" hidden={collapsed}>
        <div className="chat-sidebar-tools">
          <form
            className="chat-sidebar-search"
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
            <label className="visually-hidden" htmlFor={`${id}-search`}>
              Поиск чатов
            </label>
            <input
              id={`${id}-search`}
              type="search"
              placeholder="Поиск чатов"
              value={query}
              onChange={(event) => {
                const value = event.target.value;
                setQuery(value);
                if (!value.trim() && filters.q)
                  setFilters((previous) => ({ ...previous, q: undefined }));
              }}
            />
            <button type="submit" aria-label="Найти" title="Найти чат">
              <Icon name="search" size={18} />
            </button>
          </form>
          <details
            className="chat-sidebar-filter"
            onToggle={(event) => opened(event.currentTarget)}
          >
            <summary
              aria-label="Фильтры чатов"
              title="Фильтры чатов"
              className={
                filters.status === "archived" ? "chat-filter-active" : undefined
              }
            >
              <svg
                aria-hidden="true"
                width="20"
                height="20"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
              >
                <path d="M3 7h3m5 0h10M3 17h10m5 0h3" />
                <circle cx="8.5" cy="7" r="2.5" />
                <circle cx="15.5" cy="17" r="2.5" />
              </svg>
            </summary>
            <div className="chat-filter-content">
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
            </div>
          </details>
        </div>
        {(error || notice) && (
          <p role="alert" className="workspace-header-error">
            {error || notice}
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
              <ul className="sidebar-chat-list">
                {list.chats.map((row) => {
                  const chat = currentChat?.id === row.id ? currentChat : row;
                  const disabled =
                    actionsBusy || (chat.id === chatId && currentBlocked);
                  return (
                    <li key={chat.id} className="sidebar-chat-row">
                      <Link
                        to={`/w/${encodeURIComponent(workspaceId)}/chats/${encodeURIComponent(chat.id)}`}
                        aria-current={chat.id === chatId ? "page" : undefined}
                        title={chat.title}
                      >
                        {chat.title}
                      </Link>
                      <details
                        className="chat-row-menu"
                        onToggle={(event) => opened(event.currentTarget)}
                      >
                        <summary
                          aria-label={`Действия с чатом «${chat.title}»`}
                          title="Действия с чатом"
                          aria-disabled={disabled || (!canWrite && !canDelete)}
                          onClick={(event) => {
                            if (disabled || (!canWrite && !canDelete))
                              event.preventDefault();
                          }}
                        >
                          <Icon name="dots-vertical" size={20} />
                        </summary>
                        <div className="chat-row-menu-content">
                          <button
                            type="button"
                            disabled={
                              disabled ||
                              !canWrite ||
                              chat.status === "archived"
                            }
                            onClick={(event) =>
                              action(
                                event.currentTarget.closest("details"),
                                chat,
                                "rename",
                              )
                            }
                          >
                            Переименовать
                          </button>
                          <button
                            type="button"
                            disabled={disabled || !canWrite}
                            onClick={(event) =>
                              action(
                                event.currentTarget.closest("details"),
                                chat,
                                "archive",
                              )
                            }
                          >
                            {chat.status === "active"
                              ? "В архив"
                              : "Вернуть из архива"}
                          </button>
                          <button
                            type="button"
                            disabled={disabled || !canDelete}
                            onClick={(event) =>
                              action(
                                event.currentTarget.closest("details"),
                                chat,
                                "delete",
                              )
                            }
                          >
                            Удалить чат
                          </button>
                        </div>
                      </details>
                    </li>
                  );
                })}
              </ul>
            )}
            {list.loadMoreError && <p role="alert">{list.loadMoreError}</p>}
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
      </div>
    </section>
  );
}
