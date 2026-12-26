import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "../../components/Icon";
import type { useMessageSender } from "../../hooks/useMessageSender";
import type { ChatScope } from "./ChatScopeSelector";
import "./message-composer.css";

interface Props {
  sender: ReturnType<typeof useMessageSender>;
  scope: ChatScope | null;
  attemptInHistory?: boolean;
  disabled: boolean;
  generating: boolean;
  historyReady?: boolean;
  scopeBlocked?: boolean;
  onScopeChange?: (scope: ChatScope) => void;
}

export function MessageComposer({
  sender,
  attemptInHistory = false,
  scope,
  disabled,
  generating,
  historyReady = true,
  scopeBlocked = false,
  onScopeChange,
}: Props) {
  const [question, setQuestion] = useState("");
  const [useHistory, setUseHistory] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const input = useRef<HTMLTextAreaElement>(null);
  const focusAfterEdit = useRef(false);
  const length = Array.from(question.trim()).length;
  const waiting = sender.retryAt !== null && now < sender.retryAt;
  const locked = disabled || sender.hasAttempt || generating || !historyReady;

  useLayoutEffect(() => {
    const element = input.current;
    if (!element) return;
    element.style.height = "32px";
    element.style.height = `${Math.min(56, Math.max(32, element.scrollHeight))}px`;
    if (focusAfterEdit.current && !locked) {
      element.focus();
      focusAfterEdit.current = false;
    }
  }, [question, locked]);

  useEffect(() => {
    if (sender.retryAt === null) return;
    const deadline = sender.retryAt;
    let timer: ReturnType<typeof setTimeout>;
    const wake = () => {
      const current = Date.now();
      setNow(current);
      if (current < deadline)
        timer = setTimeout(wake, Math.min(2147483647, deadline - current));
    };
    timer = setTimeout(
      wake,
      Math.min(2147483647, Math.max(1, deadline - Date.now())),
    );
    return () => clearTimeout(timer);
  }, [sender.retryAt]);

  function submit() {
    // В т.ч. Enter проходит через те же ограничения, что и кнопка.
    if (locked || scopeBlocked || !scope || length < 1 || length > 2000) return;
    if (sender.send({ question, scope, use_history: useHistory }))
      setQuestion("");
  }

  return (
    <div className="chat-composer-area message-composer-area">
      {sender.phase === "sending" && (
        <div role="status" className="message-send-status">
          <p>Готовим ответ…</p>
        </div>
      )}
      {sender.error && (
        <div className="chat-notice chat-notice--error" role="alert">
          {sender.request && !attemptInHistory && (
            <p className="message-attempt-question">
              {sender.request.question}
            </p>
          )}
          <p>{sender.error}</p>
          <div className="message-retry-actions">
            {["retryable", "waiting"].includes(sender.phase) && (
              <button
                type="button"
                className="upload-cancel-button"
                disabled={disabled || waiting}
                onClick={() => sender.retry()}
              >
                {waiting
                  ? "Повтор будет доступен после ожидания"
                  : "Повторить отправку"}
              </button>
            )}
            {["retryable", "blocked"].includes(sender.phase) && (
              <button
                type="button"
                className="upload-cancel-button"
                disabled={disabled || generating}
                onClick={() => {
                  const previous = sender.edit();
                  if (previous) {
                    onScopeChange?.(previous.scope);
                    setQuestion(previous.question);
                    setUseHistory(previous.use_history);
                    focusAfterEdit.current = true;
                  }
                }}
              >
                Изменить вопрос
              </button>
            )}
          </div>
        </div>
      )}
      {generating && !sender.hasAttempt && (
        <p role="status" className="chat-composer-note">
          В чате уже готовится ответ. Обновите историю позже.
        </p>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <label className="message-history-option">
          <input
            type="checkbox"
            checked={useHistory}
            disabled={locked}
            onChange={(event) => setUseHistory(event.target.checked)}
          />
          Учитывать предыдущие сообщения
        </label>
        <div className="chat-composer">
          <textarea
            ref={input}
            rows={1}
            aria-label="Вопрос"
            placeholder="Задайте вопрос по документам"
            value={question}
            disabled={locked}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault();
                submit();
              }
            }}
          />
          <button
            type="submit"
            className="chat-send-button"
            aria-label="Отправить вопрос"
            disabled={
              locked || scopeBlocked || !scope || length < 1 || length > 2000
            }
          >
            <Icon name="send" size={22} />
          </button>
        </div>
        <p className="chat-composer-note">
          {!scope
            ? "Выберите документы для вопроса."
            : "Факты ищем в выбранных документах."}
          {length > 2000 && " Вопрос — до 2000 символов."}
        </p>
      </form>
    </div>
  );
}
