import { DocumentPreview } from "../preview/DocumentPreview";
import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { ApiRequestError, getApiErrorMessage } from "../../api/errors";
import { messagesApi } from "../../api/messages";
import { Icon } from "../../components/Icon";
import { useChatMessages } from "../../hooks/useChatMessages";
import { recoverMessageRequest } from "../../utils/message-recovery";
import type {
  AssistantMessage,
  MessageCreate,
  SourceDetail,
} from "../../types/api-v1";
import "../../App.css";
import "./chat-history.css";

interface Props {
  workspaceId: string;
  chatId: string;
  sessionSignal: AbortSignal;
  history?: ReturnType<typeof useChatMessages>;
  renderHeader?: (refreshButton: ReactNode) => ReactNode;
  onRefresh?: () => void;
  onRetry?: (answer: AssistantMessage) => void;
  retryDisabled?: boolean;
  pendingRequest?: MessageCreate | null;
}

interface Selection {
  messageId: string;
  sourceId: string;
  signal: AbortSignal;
  trigger: HTMLButtonElement;
}

const unavailableText = "Ответ недоступен: использованный документ удалён";

function SourceCard({
  workspaceId,
  chatId,
  selection,
  onClose,
  onUnavailable,
}: Props & {
  selection: Selection;
  onClose: () => void;
  onUnavailable: (messageId: string) => void;
}) {
  const [preview, setPreview] = useState<SourceDetail | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{
    selection: Selection;
    attempt: number;
    detail: SourceDetail | null;
    error: string | null;
  } | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const abort = () => controller.abort();

    selection.signal.addEventListener("abort", abort, { once: true });
    if (selection.signal.aborted) abort();

    async function load() {
      try {
        if (controller.signal.aborted) return;

        const detail = await messagesApi.getSource(
          workspaceId,
          chatId,
          selection.messageId,
          selection.sourceId,
          controller.signal,
        );

        if (!controller.signal.aborted)
          setState({ selection, attempt, detail, error: null });
      } catch (error) {
        if (controller.signal.aborted) return;

        if (error instanceof ApiRequestError && error.status === 410) {
          onUnavailable(selection.messageId);
          return;
        }

        setState({
          selection,
          attempt,
          detail: null,
          error: getApiErrorMessage(
            error,
            "Не удалось открыть источник. Попробуйте снова.",
          ),
        });
      }
    }

    void load();

    return () => {
      selection.signal.removeEventListener("abort", abort);
      controller.abort();
    };
  }, [workspaceId, chatId, selection, attempt, onUnavailable]);

  const visible =
    state?.selection === selection && state.attempt === attempt ? state : null;
  const detail = visible?.detail;
  const context = detail?.context;
  const hasContext = context && (context.before.trim() || context.after.trim());
  const previewOpen = detail && preview === detail;

  return (
    <aside
      className="chat-sources-panel"
      aria-label="Источник ответа"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !previewOpen) {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <div className="chat-sources-header">
        <h2 tabIndex={-1} ref={heading}>
          Источник
        </h2>
        <button
          type="button"
          className="chat-close-sources"
          aria-label="Закрыть источник"
          onClick={onClose}
        >
          <Icon name="x" size={24} />
        </button>
      </div>

      <div className="chat-sources-content">
        {!visible ? (
          <p role="status">Проверяем источник…</p>
        ) : visible.error ? (
          <div role="alert">
            <p>{visible.error}</p>
            <button
              type="button"
              className="upload-cancel-button"
              onClick={() => setAttempt((value) => value + 1)}
            >
              Повторить
            </button>
          </div>
        ) : (
          detail && (
            <article className="source-card">
              <h3 className="source-card-filename">{detail.filename}</h3>
              <p>{detail.location_label}</p>

              {detail.availability === "reprocessed" && (
                <p>Документ обновлён. Показан источник исходного ответа.</p>
              )}

              {/* Цитата и соседние фрагменты уже подготовлены сервером. */}
              <blockquote className="source-card-quote">
                {detail.quote}
              </blockquote>

              <button
                type="button"
                className="upload-cancel-button"
                aria-haspopup="dialog"
                onClick={() => setPreview(detail)}
              >
                Открыть в документе
              </button>
              {previewOpen && (
                <DocumentPreview
                  workspaceId={workspaceId}
                  documentId={detail.document_id}
                  filename={detail.filename}
                  signal={selection.signal}
                  source={detail}
                  onClose={() => setPreview(null)}
                  onUnavailable={() => onUnavailable(selection.messageId)}
                />
              )}

              {hasContext ? (
                <div className="chat-source-context">
                  <h3>Контекст</h3>
                  <p>{context.before}</p>
                  <p>{detail.quote}</p>
                  <p>{context.after}</p>
                </div>
              ) : context === null ? (
                <p>Дополнительный контекст недоступен.</p>
              ) : null}
            </article>
          )
        )}
      </div>
    </aside>
  );
}

function Answer({
  message,
  onSource,
}: {
  message: AssistantMessage;
  onSource: (sourceId: string, trigger: HTMLButtonElement) => void;
}) {
  // Скрытие имеет приоритет над состоянием генерации и текстом ответа.
  if (message.redacted) return <p className="chat-notice">{unavailableText}</p>;

  if (message.generation_status === "pending")
    return (
      <p className="chat-waiting" role="status">
        Готовим ответ…
      </p>
    );

  if (message.generation_status === "failed")
    return (
      <p className="chat-notice chat-notice--error">
        {message.error?.code === "context_changed"
          ? "Документы изменились во время подготовки ответа. Ответ не сохранён."
          : message.error?.message || "Не удалось подготовить ответ."}
      </p>
    );

  return (
    <>
      {message.status === "partial" && (
        <p className="chat-notice chat-notice--warning">
          Ответ содержит неполную информацию.
        </p>
      )}

      <p className="chat-answer-text">{message.content}</p>

      {message.sources.length > 0 && (
        <div className="chat-history-sources" aria-label="Источники ответа">
          {message.sources.map((source, index) => (
            <button
              type="button"
              key={source.id}
              className="chat-sources-button"
              onClick={(event) => onSource(source.id, event.currentTarget)}
            >
              Источник {index + 1}: {source.filename}
            </button>
          ))}
        </div>
      )}
    </>
  );
}

export function ChatHistory(props: Props) {
  // Смена чата сбрасывает карточку и положение прокрутки.
  const key = `${props.workspaceId}:${props.chatId}`;
  return props.history ? (
    <History key={key} {...props} history={props.history} />
  ) : (
    <LoadedHistory key={key} {...props} />
  );
}

function LoadedHistory(props: Props) {
  const history = useChatMessages(
    props.workspaceId,
    props.chatId,
    props.sessionSignal,
  );
  return <History {...props} history={history} />;
}

function History({
  workspaceId,
  chatId,
  sessionSignal,
  history,
  renderHeader,
  onRefresh,
  onRetry,
  retryDisabled = false,
  pendingRequest,
}: Props & { history: ReturnType<typeof useChatMessages> }) {
  const { reload, redact } = history;
  const pendingQuestion =
    pendingRequest &&
    !sessionSignal.aborted &&
    !history.messages.some(
      (message) =>
        message.role === "user" &&
        message.client_message_id === pendingRequest.client_message_id,
    )
      ? pendingRequest.question
      : null;
  const [selection, setSelection] = useState<Selection | null>(null);
  const [notice, setNotice] = useState("");
  const thread = useRef<HTMLDivElement>(null);
  const initial = useRef(true);
  const following = useRef(true);
  const anchor = useRef<{ id: string; top: number } | null>(null);

  useLayoutEffect(() => {
    initial.current = true;
    anchor.current = null;
    following.current = true;
  }, [sessionSignal]);

  useLayoutEffect(() => {
    const container = thread.current;
    if (!container || history.isLoading) return;

    if (initial.current || (!anchor.current && following.current)) {
      container.scrollTop = container.scrollHeight;
      initial.current = false;
    }

    if (anchor.current && !history.isLoadingOlder) {
      const saved = anchor.current;
      const element = [
        ...container.querySelectorAll<HTMLElement>("[data-message-id]"),
      ].find((item) => item.dataset.messageId === saved.id);

      if (element)
        container.scrollTop += element.getBoundingClientRect().top - saved.top;

      anchor.current = null;
    }
  }, [
    history.messages,
    history.isLoading,
    history.isLoadingOlder,
    pendingQuestion,
  ]);

  const refresh = useCallback(() => {
    setSelection(null);
    anchor.current = null;
    initial.current = true;
    reload();
    onRefresh?.();
  }, [reload, onRefresh]);

  useEffect(() => {
    // Возврат в приложение требует свежей истории, без фонового polling.
    const onFocus = () => {
      if (!document.hidden) refresh();
    };
    const onVisible = () => {
      if (!document.hidden) refresh();
    };

    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh]);

  const onUnavailable = useCallback(
    (messageId: string) => {
      redact(messageId);
      setSelection(null);
      setNotice(unavailableText);
      reload();
    },
    [redact, reload],
  );

  const selected =
    selection?.signal === sessionSignal &&
    !sessionSignal.aborted &&
    !history.isLoading &&
    history.messages.some(
      (message) =>
        message.id === selection.messageId &&
        message.role === "assistant" &&
        !message.redacted &&
        message.generation_status === "completed" &&
        message.sources.some((source) => source.id === selection.sourceId),
    )
      ? selection
      : null;

  function closeSource() {
    if (selected?.trigger.isConnected) selected.trigger.focus();
    setSelection(null);
  }

  const refreshButton = (
    <button
      type="button"
      className="chat-history-refresh"
      aria-label="Обновить историю"
      title="Обновить историю"
      disabled={history.isLoading}
      onClick={refresh}
    >
      <svg
        aria-hidden="true"
        width="18"
        height="18"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M20 10a8 8 0 1 0-.8 6M20 4v6h-6" />
      </svg>
    </button>
  );

  const content = (
    <div className="chat-history-layout">
      <section className="chat-history-main" aria-label="История чата">
        {notice && !sessionSignal.aborted && (
          <p role="status" className="chat-notice">
            {notice}
          </p>
        )}

        <div
          className="chat-thread"
          ref={thread}
          onScroll={(event) => {
            const element = event.currentTarget;
            following.current =
              element.scrollHeight - element.scrollTop - element.clientHeight <
              48;
          }}
          tabIndex={0}
          aria-label="Сообщения"
        >
          {history.isLoading ? (
            <p role="status">Загружаем историю…</p>
          ) : history.error ? (
            <div role="alert">
              <p>{history.error}</p>
              <button
                type="button"
                className="upload-cancel-button"
                onClick={refresh}
              >
                Повторить
              </button>
            </div>
          ) : (
            <>
              {history.hasOlder && (
                <button
                  type="button"
                  className="upload-cancel-button chat-history-older"
                  disabled={history.isLoadingOlder}
                  onClick={() => {
                    const container = thread.current;
                    const top = container?.getBoundingClientRect().top ?? 0;
                    const first = [
                      ...(container?.querySelectorAll<HTMLElement>(
                        "[data-message-id]",
                      ) ?? []),
                    ].find(
                      (element) => element.getBoundingClientRect().bottom > top,
                    );

                    anchor.current = first
                      ? {
                          id: first.dataset.messageId!,
                          top: first.getBoundingClientRect().top,
                        }
                      : null;

                    void history.loadOlder();
                  }}
                >
                  {history.isLoadingOlder
                    ? "Загружаем…"
                    : "Более старые сообщения"}
                </button>
              )}

              {history.olderError && <p role="alert">{history.olderError}</p>}

              {history.messages.length === 0 && !pendingQuestion ? (
                <p className="chat-welcome">В этом чате пока нет сообщений.</p>
              ) : (
                <ol className="chat-messages chat-history-messages">
                  {history.messages.map((message) => (
                    <li
                      key={message.id}
                      data-message-id={message.id}
                      className={
                        message.role === "user"
                          ? "chat-user-message"
                          : "chat-answer"
                      }
                      aria-label={
                        message.role === "user" ? "Ваш вопрос" : "Ответ FinDocs"
                      }
                    >
                      {message.role === "user" ? (
                        message.content
                      ) : (
                        <Answer
                          message={message}
                          onSource={(sourceId, trigger) => {
                            setNotice("");
                            setSelection({
                              messageId: message.id,
                              sourceId,
                              signal: sessionSignal,
                              trigger,
                            });
                          }}
                        />
                      )}
                      {onRetry &&
                        message.role === "assistant" &&
                        recoverMessageRequest(history.messages, message) && (
                          <button
                            type="button"
                            className="upload-cancel-button"
                            disabled={
                              retryDisabled ||
                              history.isLoading ||
                              history.isLoadingOlder
                            }
                            onClick={() => onRetry(message)}
                          >
                            {message.generation_status === "pending"
                              ? "Проверить ответ"
                              : "Повторить отправку"}
                          </button>
                        )}
                    </li>
                  ))}
                  {pendingQuestion && (
                    <li className="chat-user-message" aria-label="Ваш вопрос">
                      {pendingQuestion}
                    </li>
                  )}
                </ol>
              )}
            </>
          )}
        </div>
      </section>

      {selected && (
        <SourceCard
          workspaceId={workspaceId}
          chatId={chatId}
          sessionSignal={sessionSignal}
          selection={selected}
          onClose={closeSource}
          onUnavailable={onUnavailable}
        />
      )}
    </div>
  );

  return (
    <>
      {renderHeader ? renderHeader(refreshButton) : refreshButton}
      {content}
    </>
  );
}
