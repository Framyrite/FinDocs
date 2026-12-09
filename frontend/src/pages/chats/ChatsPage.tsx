import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { chatsApi } from "../../api/chats";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../../api/errors";
import { useAuth } from "../../auth/auth-context";
import { getPersonalLibraryPath } from "../../auth/auth-navigation";
import { WorkspaceHeader } from "../../components/WorkspaceHeader";
import { usePersonalWorkspace } from "../../hooks/usePersonalWorkspace";
import { useChatMessages } from "../../hooks/useChatMessages";
import { useMessageSender } from "../../hooks/useMessageSender";
import { MessageComposer } from "./MessageComposer";
import type { Chat, ChatPatch } from "../../types/api-v1";
import { ChatHistory } from "./ChatHistory";
import { ChatScopeSelector } from "./ChatScopeSelector";
import type { ChatScope } from "./ChatScopeSelector";
import "../../App.css";
import "./chats.css";

function ChatDialog({
  chat,
  kind,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  chat: Chat;
  kind: "rename" | "delete";
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: (title: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState(chat.title);
  const [validation, setValidation] = useState("");

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className="upload-dialog chats-dialog"
      aria-labelledby="chat-dialog-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const value = title.trim();

          if (
            kind === "rename" &&
            (Array.from(value).length < 1 || Array.from(value).length > 120)
          ) {
            setValidation("Название должно содержать от 1 до 120 символов.");
            return;
          }

          setValidation("");
          onConfirm(value);
        }}
      >
        <h2 id="chat-dialog-title">
          {kind === "rename" ? "Переименовать чат" : "Удалить чат?"}
        </h2>

        {kind === "rename" ? (
          <label>
            Название чата
            <input
              autoFocus
              value={title}
              disabled={busy}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
        ) : (
          <p>«{chat.title}» и его история будут удалены.</p>
        )}

        {(validation || error) && <p role="alert">{validation || error}</p>}

        <div className="chats-dialog-actions">
          <button
            type="button"
            className="upload-cancel-button"
            autoFocus={kind === "delete"}
            disabled={busy}
            onClick={onCancel}
          >
            Отмена
          </button>
          <button type="submit" className="upload-button" disabled={busy}>
            {busy ? "Сохраняем…" : kind === "rename" ? "Сохранить" : "Удалить"}
          </button>
        </div>
      </form>
    </dialog>
  );
}

export function ChatsPage() {
  const { session, sessionSignal, sessionVersion } = useAuth();
  const { chatId } = useParams();

  if (!session || !chatId || sessionSignal.aborted) return null;

  return (
    <ChatWorkspace
      key={`${sessionVersion}:${session.personal_workspace_id}:${chatId}`}
      workspaceId={session.personal_workspace_id}
      chatId={chatId}
      sessionSignal={sessionSignal}
    />
  );
}

function ChatWorkspace({
  workspaceId,
  chatId,
  sessionSignal,
}: {
  workspaceId: string;
  chatId: string;
  sessionSignal: AbortSignal;
}) {
  const workspace = usePersonalWorkspace(workspaceId, sessionSignal);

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
          <ChatDetails
            workspaceId={workspaceId}
            chatId={chatId}
            sessionSignal={sessionSignal}
            writable={workspace.workspace?.status === "active"}
          />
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
  refreshRequested: boolean;
  reload: () => Promise<void>;
}

function ChatDetails({
  workspaceId,
  chatId,
  sessionSignal,
  writable,
}: {
  workspaceId: string;
  chatId: string;
  sessionSignal: AbortSignal;
  writable: boolean;
}) {
  const navigate = useNavigate();
  const [chat, setChat] = useState<Chat | null>(null);
  const [scope, setScope] = useState<ChatScope | null>(null);
  const [scopeReview, setScopeReview] = useState<{
    value: ChatScope | null;
    blocked: boolean;
  }>({ value: null, blocked: false });
  const scopeBlocked =
    scope?.type === "documents" &&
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

  const active = useRef<Runtime | null>(null);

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
      if (context.busy || context.reading) return;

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
      context.controller.signal.aborted ||
      !writable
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
      } else {
        await chatsApi.deleteChat(
          workspaceId,
          target.id,
          context.controller.signal,
        );

        if (current())
          navigate(getPersonalLibraryPath(workspaceId), { replace: true });
      }
    } catch (failure) {
      if (!current()) return;

      if (
        !patch &&
        failure instanceof ApiRequestError &&
        failure.status === 404
      ) {
        navigate(getPersonalLibraryPath(workspaceId), { replace: true });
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

  return (
    <section className="chat-panel chats-detail" aria-label="Выбранный чат">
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
          <div className="chat-header">
            <h1 className="chat-title">{chat.title}</h1>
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
                sender.hasAttempt ||
                chat.status === "archived"
              }
            />
            <div className="chats-actions">
              <button
                type="button"
                className="upload-cancel-button"
                disabled={
                  !writable ||
                  busy ||
                  refreshing ||
                  sender.hasAttempt ||
                  chat.status === "archived"
                }
                onClick={() => {
                  setNotice("");
                  setDialog({ kind: "rename", chat });
                }}
              >
                Переименовать
              </button>

              <button
                type="button"
                className="upload-cancel-button"
                disabled={!writable || busy || refreshing || sender.hasAttempt}
                onClick={() =>
                  void mutate(chat, {
                    version: chat.version,
                    status: chat.status === "active" ? "archived" : "active",
                  })
                }
              >
                {chat.status === "active" ? "В архив" : "Вернуть из архива"}
              </button>

              <button
                type="button"
                className="upload-cancel-button"
                disabled={!writable || busy || refreshing || sender.hasAttempt}
                onClick={() => {
                  setNotice("");
                  setDialog({ kind: "delete", chat });
                }}
              >
                Удалить чат
              </button>
            </div>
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

          <ChatHistory
            workspaceId={workspaceId}
            chatId={chat.id}
            sessionSignal={sessionSignal}
            history={history}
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
            scope={scope}
            generating={generating}
            historyReady={
              !history.isLoading && !history.error && !history.isRecovering
            }
            scopeBlocked={scopeBlocked}
            onScopeChange={setScope}
            disabled={
              !writable || busy || refreshing || chat.status === "archived"
            }
          />

          {dialog &&
            writable &&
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
