import { useContext } from "react";
import { WorkspaceContext } from "../../workspaces/workspace-context";
import type { ReactNode } from "react";
import { ChatDialog } from "./ChatDialog";
import { useChatListActions } from "../../hooks/useChatListActions";
import type {
  ChatActionKind,
  SelectedChatActions,
  SelectedChatState,
} from "./chat-actions";
import { ChatSidebar } from "./ChatSidebar";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useId,
} from "react";
import { useNavigate, useParams } from "react-router-dom";
import { chatsApi } from "../../api/chats";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../../api/errors";
import { useAuth } from "../../auth/auth-context";
import { Icon } from "../../components/Icon";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import { useCurrentWorkspace } from "../../hooks/useCurrentWorkspace";
import { useChatScope } from "../../hooks/useChatScope";
import { useChatMessages } from "../../hooks/useChatMessages";
import { useMessageSender } from "../../hooks/useMessageSender";
import { MessageComposer } from "./MessageComposer";
import type { Chat, ChatPatch } from "../../types/api-v1";
import { ChatHistory } from "./ChatHistory";
import { ChatScopeSelector } from "./ChatScopeSelector";
import type { ChatScope } from "./ChatScopeSelector";
import "../../App.css";
import "./chats.css";

export function ChatsPage() {
  const { session, sessionSignal, sessionVersion } = useAuth();
  const { chatId } = useParams();

  const inherited = useContext(WorkspaceContext);
  const { workspaceId: routeId } = useParams();
  const workspaceId = routeId ?? session?.personal_workspace_id;
  const privateSignal = inherited?.contentSignal ?? sessionSignal;
  if (!session || !workspaceId || privateSignal.aborted) return null;

  return (
    <ChatWorkspace
      key={`${sessionVersion}:${workspaceId}`}
      workspaceId={workspaceId}
      chatId={chatId}
      sessionSignal={privateSignal}
    />
  );
}

function ChatWorkspace({
  workspaceId,
  chatId,
  sessionSignal,
}: {
  workspaceId: string;
  chatId?: string;
  sessionSignal: AbortSignal;
}) {
  const navigate = useNavigate();
  const workspace = useCurrentWorkspace(workspaceId, sessionSignal);
  const writable = workspace.workspace?.status === "active";
  const [createSlot, setCreateSlot] = useState<HTMLSpanElement | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const sidebarId = useId();
  const selectedActions = useRef<SelectedChatActions | null>(null);
  const [selectedState, setSelectedState] = useState<SelectedChatState | null>(
    null,
  );
  const registerActions = useCallback((value: SelectedChatActions) => {
    selectedActions.current = value;
    return () => {
      if (selectedActions.current === value) {
        selectedActions.current = null;
        setSelectedState(null);
      }
    };
  }, []);
  const reportState = useCallback((next: SelectedChatState) => {
    setSelectedState((previous) =>
      previous?.chatId === next.chatId &&
      previous.chat === next.chat &&
      previous.blocked === next.blocked &&
      previous.busy === next.busy &&
      previous.dialogOpen === next.dialogOpen
        ? previous
        : next,
    );
  }, []);
  const toggleSidebar = useCallback(() => setCollapsed((value) => !value), []);
  const [refreshKey, setRefreshKey] = useState(0);
  const changed = useCallback(() => setRefreshKey((value) => value + 1), []);
  const listActions = useChatListActions({
    workspaceId,
    sessionSignal,
    writable,
    canDelete: workspace.canRead,
    onUpdated: (value) => {
      if (selectedActions.current?.chatId === value.id)
        selectedActions.current.apply(value);
    },
    onDeleted: (id) => {
      if (chatId === id)
        navigate(`/w/${encodeURIComponent(workspaceId)}/chats`, {
          replace: true,
        });
    },
    onUnavailable: (id) => {
      if (selectedActions.current?.chatId === id)
        selectedActions.current.unavailable();
    },
    onConflict: (id) => {
      if (selectedActions.current?.chatId === id)
        selectedActions.current.refresh();
    },
    onChanged: changed,
  });
  function requestAction(target: Chat, kind: ChatActionKind) {
    if (
      !(kind === "delete" ? workspace.canRead : writable) ||
      listActions.busy ||
      listActions.dialog ||
      selectedState?.busy ||
      selectedState?.dialogOpen
    )
      return;
    if (target.id === chatId) selectedActions.current?.request(kind);
    else listActions.open(target, kind);
  }
  const collapseButton = (
    <>
      <button
        type="button"
        className="chat-sidebar-toggle"
        aria-label={
          collapsed ? "Развернуть панель чатов" : "Свернуть панель чатов"
        }
        title={collapsed ? "Развернуть панель чатов" : "Свернуть панель чатов"}
        aria-expanded={!collapsed}
        aria-controls={sidebarId}
        onClick={toggleSidebar}
      >
        <Icon name="sidebar" size={22} />
      </button>
      {collapsed && <span className="chat-create-slot" ref={setCreateSlot} />}
    </>
  );

  return (
    <div className="app-shell chats-page">
      <WorkspaceHeader
        workspaceId={workspaceId}
        sessionSignal={sessionSignal}
        tab="chats"
        canRead={workspace.canRead}
        canWrite={workspace.workspace?.status === "active"}
      />

      <main className="app-workspace" aria-label="Чат">
        {workspace.isLoading ? (
          <p role="status">Открываем пространство…</p>
        ) : !workspace.canRead ? (
          <div role="alert">
            <h2>Чат недоступен</h2>
            <p>{workspace.error || "Нет доступа к пространству."}</p>
            <button
              type="button"
              className="upload-cancel-button"
              onClick={workspace.reload}
            >
              Повторить
            </button>
          </div>
        ) : (
          <div className="chats-workspace">
            <ChatSidebar
              workspaceId={workspaceId}
              chatId={chatId}
              sessionSignal={sessionSignal}
              canDelete={workspace.canRead}
              canWrite={workspace.workspace?.status === "active"}
              refreshKey={refreshKey}
              id={sidebarId}
              collapsed={collapsed}
              createSlot={createSlot}
              currentChat={
                selectedState && selectedState.chatId === chatId
                  ? selectedState.chat
                  : null
              }
              currentBlocked={Boolean(
                chatId &&
                (selectedState?.chatId !== chatId || selectedState.blocked),
              )}
              actionsBusy={
                listActions.busy ||
                Boolean(selectedState?.busy || selectedState?.dialogOpen) ||
                Boolean(listActions.dialog)
              }
              onAction={requestAction}
              notice={listActions.notice}
            />
            {chatId ? (
              <ChatDetails
                key={chatId}
                workspaceId={workspaceId}
                chatId={chatId}
                sessionSignal={sessionSignal}
                canDelete={workspace.canRead}
                writable={workspace.workspace?.status === "active"}
                onChanged={changed}
                externalBusy={listActions.busyId === chatId}
                collapseButton={collapseButton}
                onRegisterActions={registerActions}
                onState={reportState}
              />
            ) : (
              <section
                className="chat-panel chats-detail"
                aria-label="Выбранный чат"
              >
                <div className="chat-header">
                  {collapseButton}
                  <h1 className="chat-title">Ваши чаты</h1>
                </div>
                <div className="chats-empty chats-selection-empty">
                  <p>Выберите разговор слева или создайте новый чат.</p>
                </div>
              </section>
            )}
            {listActions.dialog &&
              (listActions.dialog.kind === "delete"
                ? workspace.canRead
                : writable) && (
                <ChatDialog
                  {...listActions.dialog}
                  busy={listActions.busy}
                  error={listActions.error}
                  onCancel={listActions.cancel}
                  onConfirm={listActions.confirm}
                />
              )}
          </div>
        )}
      </main>
    </div>
  );
}

interface Runtime {
  epoch: number;
  blocked: boolean;
  loaded: boolean;
  controller: AbortController;
  busy: boolean;
  reading: boolean;
  externalBusy: boolean;
  refreshRequested: boolean;
  reload: () => Promise<void>;
}

function ChatDetails({
  workspaceId,
  chatId,
  sessionSignal,
  writable,
  canDelete,
  onChanged,
  externalBusy,
  collapseButton,
  onRegisterActions,
  onState,
}: {
  workspaceId: string;
  chatId: string;
  sessionSignal: AbortSignal;
  writable: boolean;
  canDelete: boolean;
  onChanged: () => void;
  externalBusy: boolean;
  collapseButton: ReactNode;
  onRegisterActions: (value: SelectedChatActions) => () => void;
  onState: (value: SelectedChatState) => void;
}) {
  const navigate = useNavigate();
  const active = useRef<Runtime | null>(null);
  const externalStatus = useRef(externalBusy);
  useLayoutEffect(() => {
    externalStatus.current = externalBusy;
    const context = active.current;
    if (context) {
      context.externalBusy = externalBusy;
      if (!externalBusy && context.refreshRequested) void context.reload();
    }
  }, [externalBusy]);
  const [chat, setChat] = useState<Chat | null>(null);
  const [scope, setScope] = useChatScope(sessionSignal, workspaceId, chatId);
  const [scopeReview, setScopeReview] = useState<{
    value: ChatScope | null;
    blocked: boolean;
  }>({ value: null, blocked: false });
  const scopeBlocked =
    (scope?.type === "documents" || scope?.type === "folders") &&
    (scopeReview.value !== scope || scopeReview.blocked);
  const reviewScope = useCallback(
    (value: ChatScope | null, blocked: boolean) => {
      setScopeReview((previous) =>
        previous.value === value && previous.blocked === blocked
          ? previous
          : { value, blocked },
      );
    },
    [],
  );
  const [metadataRefresh, setMetadataRefresh] = useState(0);
  const refreshMetadata = useCallback(
    () => setMetadataRefresh((value) => value + 1),
    [],
  );
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [metadataWarning, setMetadataWarning] = useState("");
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<{
    kind: "rename" | "delete";
    chat: Chat;
  } | null>(null);

  const history = useChatMessages(
    chat ? workspaceId : null,
    chat?.id ?? null,
    sessionSignal,
  );
  const generating =
    Boolean(chat?.generating) ||
    history.messages.some(
      (message) =>
        message.role === "assistant" && message.generation_status === "pending",
    );
  const sender = useMessageSender({
    workspaceId,
    chatId,
    sessionSignal,
    canSend: writable && chat?.status === "active",
    canStart:
      !scopeBlocked &&
      !history.isLoading &&
      !history.error &&
      !history.isRecovering,
    historyMessages: history.messages,
    generating,
    onExchange: (exchange) => {
      const context = active.current;
      if (!context || context.blocked || context.controller.signal.aborted)
        return;
      context.epoch++;
      context.loaded = true;
      setMetadataWarning("");
      setError("");
      setChat((previous) =>
        previous && previous.version > exchange.chat.version
          ? previous
          : exchange.chat,
      );
      onChanged();
      if (!history.receive([exchange.user_message, exchange.assistant_message]))
        history.reload();
    },
    onRefresh: (received) => {
      if (!received) history.reload();
      void active.current?.reload();
    },
  });

  useEffect(() => {
    const context: Runtime = {
      epoch: 0,
      blocked: false,
      loaded: false,
      controller: new AbortController(),
      busy: false,
      reading: false,
      externalBusy: externalStatus.current,
      refreshRequested: false,
      reload: async () => {},
    };

    active.current = context;

    const current = () =>
      active.current === context && !context.controller.signal.aborted;

    const abort = () => {
      context.controller.abort();
      if (active.current === context) {
        setChat(null);
        setDialog(null);
      }
    };

    sessionSignal.addEventListener("abort", abort, { once: true });
    if (sessionSignal.aborted) abort();

    context.reload = async () => {
      if (!current()) return;
      context.refreshRequested = true;

      // Перепроверка не отменяет уже отправленный PATCH или DELETE.
      if (context.busy || context.reading || context.externalBusy) return;

      context.reading = true;
      setRefreshing(true);

      try {
        while (current() && context.refreshRequested) {
          context.refreshRequested = false;

          try {
            const started = context.epoch;
            const value = await chatsApi.getChat(
              workspaceId,
              chatId,
              context.controller.signal,
            );

            if (!current()) return;
            if (started !== context.epoch) {
              context.refreshRequested = true;
              continue;
            }
            context.blocked = false;
            context.loaded = true;
            setMetadataWarning("");
            setChat((previous) =>
              previous && previous.version > value.version ? previous : value,
            );
            setError("");
          } catch (failure) {
            if (!current()) return;

            const inaccessible =
              failure instanceof ApiResponseError ||
              (failure instanceof ApiRequestError &&
                [401, 403, 404].includes(failure.status));
            const message = getApiErrorMessage(
              failure,
              "Не удалось открыть чат. Попробуйте снова.",
            );
            if (inaccessible || !context.loaded) {
              context.blocked = inaccessible;
              context.loaded = false;
              setChat(null);
              setDialog(null);
              setError(message);
            } else {
              // Временный сбой обновления не отменяет сохранённый запрос и возможность повтора.
              setMetadataWarning(message);
            }
          }
        }
      } finally {
        context.reading = false;
        if (current()) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    };

    const focus = () => {
      if (!document.hidden) void context.reload();
    };

    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    void context.reload();

    return () => {
      sessionSignal.removeEventListener("abort", abort);
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
      context.controller.abort();
      if (active.current === context) active.current = null;
    };
  }, [workspaceId, chatId, sessionSignal]);

  useEffect(() => {
    if (metadataRefresh > 0) void active.current?.reload();
  }, [metadataRefresh]);

  async function mutate(target: Chat, patch?: ChatPatch) {
    const context = active.current;

    if (
      !context ||
      context.busy ||
      context.reading ||
      context.externalBusy ||
      context.controller.signal.aborted ||
      !(patch ? writable : canDelete)
    )
      return;

    if (sender.hasAttempt) return;
    context.busy = true;
    setBusy(true);
    setNotice("");

    const current = () =>
      active.current === context && !context.controller.signal.aborted;

    try {
      if (patch) {
        const value = await chatsApi.updateChat(
          workspaceId,
          target.id,
          patch,
          context.controller.signal,
        );

        if (!current()) return;
        setChat(value);
        setDialog(null);
        onChanged();
      } else {
        await chatsApi.deleteChat(
          workspaceId,
          target.id,
          context.controller.signal,
        );

        if (current()) {
          onChanged();
          navigate(`/w/${encodeURIComponent(workspaceId)}/chats`, {
            replace: true,
          });
        }
      }
    } catch (failure) {
      if (!current()) return;

      if (
        !patch &&
        failure instanceof ApiRequestError &&
        failure.status === 404
      ) {
        onChanged();
        navigate(`/w/${encodeURIComponent(workspaceId)}/chats`, {
          replace: true,
        });
        return;
      }

      setNotice(
        getApiErrorMessage(
          failure,
          "Не удалось изменить чат. Попробуйте снова.",
        ),
      );

      if (failure instanceof ApiRequestError && failure.status === 409) {
        // Версию обновляем чтением, без автоматического повторного сохранения.
        setDialog(null);
        context.refreshRequested = true;
      }

      if (
        failure instanceof ApiRequestError &&
        [401, 403, 404].includes(failure.status)
      ) {
        setChat(null);
        setDialog(null);
        setError("Чат больше недоступен.");
      }
    } finally {
      context.busy = false;
      if (current()) {
        setBusy(false);
        if (context.refreshRequested) void context.reload();
      }
    }
  }

  const currentAction = useRef<(kind: ChatActionKind) => void>(() => {});
  useLayoutEffect(() => {
    currentAction.current = (kind) => {
      const context = active.current;
      if (
        !chat ||
        !context ||
        context.controller.signal.aborted ||
        context.reading ||
        context.busy ||
        context.externalBusy ||
        context.blocked ||
        !context.loaded ||
        !(kind === "delete" ? canDelete : writable) ||
        sender.hasAttempt
      )
        return;
      if (kind === "rename" && chat.status === "archived") return;
      setNotice("");
      if (kind === "archive")
        void mutate(chat, {
          version: chat.version,
          status: chat.status === "active" ? "archived" : "active",
        });
      else setDialog({ kind, chat });
    };
  });
  useEffect(
    () =>
      onRegisterActions({
        chatId,
        request: (kind) => currentAction.current(kind),
        apply: (value) => {
          const context = active.current;
          if (!context || context.controller.signal.aborted || context.blocked)
            return;
          context.epoch++;
          setChat((previous) =>
            previous && previous.version > value.version ? previous : value,
          );
        },
        refresh: () => {
          void active.current?.reload();
        },
        unavailable: () => {
          const context = active.current;
          if (!context || context.controller.signal.aborted) return;
          context.blocked = true;
          context.epoch++;
          setChat(null);
          setDialog(null);
          setError("Чат больше недоступен.");
        },
      }),
    [chatId, onRegisterActions],
  );
  useEffect(() => {
    onState({
      chatId,
      chat,
      blocked:
        !chat ||
        loading ||
        busy ||
        refreshing ||
        externalBusy ||
        sender.hasAttempt,
      busy,
      dialogOpen: dialog !== null,
    });
  }, [
    chatId,
    chat,
    loading,
    busy,
    refreshing,
    externalBusy,
    sender.hasAttempt,
    dialog,
    onState,
  ]);

  return (
    <section className="chat-panel chats-detail" aria-label="Выбранный чат">
      {(loading || error || !chat) && (
        <div className="chat-header">{collapseButton}</div>
      )}
      {loading ? (
        <p role="status" className="chats-message">
          Загружаем чат…
        </p>
      ) : error || !chat ? (
        <div role="alert" className="chats-message">
          <h2>Чат недоступен</h2>
          <p>{error}</p>
          <button
            type="button"
            className="upload-cancel-button"
            disabled={refreshing}
            onClick={() => void active.current?.reload()}
          >
            Повторить
          </button>
        </div>
      ) : (
        <>
          <ChatHistory
            workspaceId={workspaceId}
            chatId={chat.id}
            sessionSignal={sessionSignal}
            history={history}
            renderHeader={(refreshButton) => (
              <>
                <div className="chat-header">
                  {collapseButton}
                  <h1
                    className="chat-title"
                    title={
                      writable && chat.status === "active"
                        ? "Дважды нажмите, чтобы переименовать чат"
                        : undefined
                    }
                    onDoubleClick={() => currentAction.current("rename")}
                  >
                    {chat.title}
                  </h1>
                  {refreshButton}
                  <ChatScopeSelector
                    workspaceId={workspaceId}
                    sessionSignal={sessionSignal}
                    value={scope}
                    onChange={setScope}
                    onValidationChange={reviewScope}
                    disabled={
                      !writable ||
                      busy ||
                      refreshing ||
                      externalBusy ||
                      sender.hasAttempt ||
                      chat.status === "archived"
                    }
                  />
                </div>

                {!dialog && (notice || metadataWarning) && (
                  <p role="alert" className="chats-message">
                    {notice || metadataWarning}
                  </p>
                )}

                {(!writable || chat.status === "archived") && (
                  <p className="chats-message" role="status">
                    {!writable
                      ? "Пространство в архиве. Доступно только чтение."
                      : "Чат в архиве. Доступно только чтение."}
                  </p>
                )}
              </>
            )}
            pendingRequest={sender.phase === "blocked" ? null : sender.request}
            onRefresh={refreshMetadata}
            onRetry={sender.recover}
            retryDisabled={
              !writable ||
              busy ||
              refreshing ||
              sender.hasAttempt ||
              chat.status === "archived"
            }
          />
          <MessageComposer
            sender={sender}
            attemptInHistory={
              sender.phase !== "blocked" && !history.isLoading && !history.error
            }
            scope={scope}
            generating={generating}
            historyReady={
              !history.isLoading && !history.error && !history.isRecovering
            }
            scopeBlocked={scopeBlocked}
            onScopeChange={setScope}
            disabled={
              !writable ||
              busy ||
              refreshing ||
              externalBusy ||
              chat.status === "archived"
            }
          />

          {dialog &&
            (dialog.kind === "delete" ? canDelete : writable) &&
            (dialog.kind === "delete" || chat.status === "active") && (
              <ChatDialog
                key={`${dialog.kind}:${dialog.chat.version}`}
                {...dialog}
                busy={busy || refreshing}
                error={notice}
                onCancel={() => {
                  if (!busy) setDialog(null);
                }}
                onConfirm={(title) =>
                  void mutate(
                    dialog.chat,
                    dialog.kind === "rename"
                      ? { version: dialog.chat.version, title }
                      : undefined,
                  )
                }
              />
            )}
        </>
      )}
    </section>
  );
}
