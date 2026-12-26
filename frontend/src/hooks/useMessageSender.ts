import { copyScope, sameScope } from "../utils/message-scope";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { recoverMessageRequest } from "../utils/message-recovery";
import { messagesApi } from "../api/messages";
import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import type {
  MessageCreate,
  MessageDraft,
  MessageExchange,
  AssistantMessage,
  Message,
} from "../types/api-v1";

export type SendPhase =
  "idle" | "sending" | "waiting" | "retryable" | "blocked";

interface Owner {
  workspaceId: string;
  chatId: string;
  sessionSignal: AbortSignal;
}

interface State {
  owner: Owner;
  phase: SendPhase;
  request: MessageCreate | null;
  error: string | null;
  retryAt: number | null;
}

interface Options extends Owner {
  canSend: boolean;
  canStart?: boolean;
  historyMessages?: Message[];
  generating: boolean;
  onExchange: (exchange: MessageExchange) => void;
  onRefresh: (received: boolean) => void;
}

interface Context {
  owner: Owner;
  controller: AbortController;
  state: State;
  edited: MessageCreate | null;
  run: () => Promise<void>;
}

function empty(owner: Owner): State {
  return { owner, phase: "idle", request: null, error: null, retryAt: null };
}

function copy(request: MessageCreate): MessageCreate {
  return {
    ...request,
    scope: copyScope(request.scope),
  };
}

function sameDraft(left: MessageDraft, right: MessageDraft): boolean {
  if (
    left.question.trim() !== right.question.trim() ||
    left.use_history !== right.use_history
  )
    return false;
  return sameScope(left.scope, right.scope);
}

function draftError(draft: MessageDraft): string | null {
  const length = Array.from(draft.question.trim()).length;

  if (length < 1 || length > 2000)
    return "Вопрос должен содержать от 1 до 2000 символов.";

  if (
    !draft.scope ||
    (draft.scope.type !== "workspace" &&
      draft.scope.type !== "documents" &&
      draft.scope.type !== "folders")
  )
    return "Выберите документы для вопроса.";

  if (
    draft.scope.type === "documents" &&
    (draft.scope.document_ids.length < 1 ||
      draft.scope.document_ids.length > 100 ||
      new Set(draft.scope.document_ids).size !==
        draft.scope.document_ids.length ||
      draft.scope.document_ids.some((id) => !id.trim()))
  )
    return "Выберите от 1 до 100 разных документов.";

  if (
    draft.scope.type === "folders" &&
    (draft.scope.folder_ids.length < 1 ||
      draft.scope.folder_ids.length > 20 ||
      new Set(draft.scope.folder_ids).size !== draft.scope.folder_ids.length ||
      draft.scope.folder_ids.some((id) => !id.trim()) ||
      typeof draft.scope.include_subfolders !== "boolean")
  )
    return "Выберите от 1 до 20 разных папок.";
  if (typeof draft.use_history !== "boolean")
    return "Укажите, нужно ли учитывать историю чата.";

  return null;
}

export function useMessageSender(options: Options) {
  const { workspaceId, chatId, sessionSignal } = options;

  const owner = useMemo(
    () => ({ workspaceId, chatId, sessionSignal }),
    [workspaceId, chatId, sessionSignal],
  );

  const latest = useRef({ owner, options });
  useLayoutEffect(() => {
    latest.current = { owner, options };
  }, [owner, options]);

  const active = useRef<Context | null>(null);
  const [state, setState] = useState(() => empty(owner));

  useEffect(() => {
    const context: Context = {
      owner,
      controller: new AbortController(),
      state: empty(owner),
      edited: null,
      run: async () => {},
    };

    active.current = context;

    const current = () =>
      active.current === context &&
      latest.current.owner === owner &&
      !context.controller.signal.aborted;

    const publish = (next: Partial<State>) => {
      if (!current()) return;
      context.state = { ...context.state, ...next };
      setState(context.state);
    };

    const abort = () => {
      context.controller.abort();
      context.edited = null;
      context.state = empty(owner);

      if (active.current === context) {
        active.current = null;
        setState(empty(owner));
      }
    };

    sessionSignal.addEventListener("abort", abort, { once: true });
    if (sessionSignal.aborted) abort();

    context.run = async () => {
      if (
        !current() ||
        !context.state.request ||
        context.state.phase === "sending"
      )
        return;

      const request = copy(context.state.request);
      publish({ phase: "sending", error: null, retryAt: null });

      let received = false;
      try {
        const exchange = await messagesApi.createMessage(
          workspaceId,
          chatId,
          request,
          context.controller.signal,
        );

        if (!current()) return;

        latest.current.options.onExchange(exchange);
        received = true;
        const answer = exchange.assistant_message;

        if (answer.redacted || answer.generation_status === "completed") {
          publish({ phase: "idle", request: null, error: null, retryAt: null });
        } else if (answer.generation_status === "pending") {
          publish({
            phase: "waiting",
            error: "Ответ ещё готовится. Повторите проверку немного позже.",
            retryAt: Date.now() + 5000,
          });
        } else {
          publish({
            phase: "retryable",
            error: answer.error?.message || "Не удалось подготовить ответ.",
            retryAt: null,
          });
        }
      } catch (failure) {
        if (!current()) return;

        const error = getApiErrorMessage(
          failure,
          "Не удалось отправить вопрос. Попробуйте снова.",
        );

        if (
          failure instanceof ApiRequestError &&
          ((failure.status === 409 &&
            ["message_in_progress", "chat_busy"].includes(
              failure.code || "",
            )) ||
            failure.status === 429)
        ) {
          // Ждём Retry-After, но не отправляем POST автоматически.
          publish({
            phase: "waiting",
            error,
            retryAt: Date.now() + (failure.retryAfterSeconds ?? 5) * 1000,
          });
        } else if (
          failure instanceof ApiRequestError &&
          failure.status < 500 &&
          !(failure.status === 409 && failure.code === "context_changed")
        ) {
          publish({ phase: "blocked", error, retryAt: null });
        } else {
          // После сетевого сбоя сервер уже мог принять вопрос.
          // Сохраняем исходный ключ для безопасного повтора.
          publish({ phase: "retryable", error, retryAt: null });
        }
      } finally {
        if (current()) latest.current.options.onRefresh(received);
      }
    };

    return () => {
      sessionSignal.removeEventListener("abort", abort);
      context.controller.abort();
      context.edited = null;
      context.state = empty(owner);
      if (active.current === context) active.current = null;
    };
  }, [owner, workspaceId, chatId, sessionSignal]);

  const send = useCallback(
    (draft: MessageDraft): boolean => {
      const context = active.current;
      const actual = latest.current;

      if (
        !context ||
        context.owner !== owner ||
        actual.owner !== owner ||
        context.controller.signal.aborted ||
        !actual.options.canSend ||
        actual.options.canStart === false ||
        actual.options.generating ||
        context.state.request
      )
        return false;

      const error = draftError(draft);

      if (error) {
        context.state = { ...context.state, error };
        setState(context.state);
        return false;
      }

      // Возврат из редактирования без изменения fingerprint остаётся тем же запросом.
      const request =
        context.edited && sameDraft(context.edited, draft)
          ? copy(context.edited)
          : copy({
              ...draft,
              question: draft.question.trim(),
              client_message_id: crypto.randomUUID(),
            });
      context.edited = null;

      context.state = { ...context.state, request };
      void context.run();

      // Форма очищается сразу после принятия вопроса, до завершения POST.
      return true;
    },
    [owner],
  );

  const retry = useCallback((): boolean => {
    const context = active.current;

    if (
      !context ||
      context.owner !== owner ||
      latest.current.owner !== owner ||
      context.controller.signal.aborted ||
      !latest.current.options.canSend ||
      !context.state.request ||
      !["retryable", "waiting"].includes(context.state.phase) ||
      (context.state.retryAt !== null && Date.now() < context.state.retryAt)
    )
      return false;

    // generating не запрещает чтение результата по исходному ключу.
    void context.run();
    return true;
  }, [owner]);

  const recover = useCallback(
    (answer: AssistantMessage): boolean => {
      const context = active.current;
      const actual = latest.current;
      if (
        !context ||
        context.owner !== owner ||
        actual.owner !== owner ||
        context.controller.signal.aborted ||
        !actual.options.canSend ||
        context.state.request
      )
        return false;
      const messages = actual.options.historyMessages ?? [];
      // Берём актуальную версию ответа, а не сохранённый обработчиком снимок.
      const current = messages.find((item) => item.id === answer.id);
      if (!current || current.role !== "assistant") return false;
      const request = recoverMessageRequest(messages, current);
      if (!request || draftError(request)) return false;
      context.edited = null;
      context.state = { ...empty(owner), request };
      void context.run();
      return true;
    },
    [owner],
  );

  // Чтение истории может подтвердить завершение попытки без повторного POST.
  useEffect(() => {
    const context = active.current;
    if (
      !context ||
      context.owner !== owner ||
      context.controller.signal.aborted ||
      !context.state.request ||
      context.state.phase === "sending"
    )
      return;
    const messages = options.historyMessages ?? [];
    const user = messages.find(
      (item) =>
        item.role === "user" &&
        item.client_message_id === context.state.request?.client_message_id,
    );
    const answer = messages.find(
      (item) => item.role === "assistant" && item.reply_to_id === user?.id,
    );
    if (
      user &&
      answer?.role === "assistant" &&
      answer.seq === user.seq + 1 &&
      (answer.generation_status === "completed" || answer.redacted)
    ) {
      context.edited = null;
      context.state = empty(owner);
      setState(context.state);
    }
  }, [owner, options.historyMessages]);

  const edit = useCallback((): MessageDraft | null => {
    const context = active.current;

    if (
      !context ||
      context.owner !== owner ||
      latest.current.owner !== owner ||
      context.controller.signal.aborted ||
      latest.current.options.generating ||
      !["retryable", "blocked"].includes(context.state.phase) ||
      !context.state.request
    )
      return null;

    context.edited = copy(context.state.request);
    const { question, scope, use_history } = copy(context.state.request);
    context.state = empty(owner);
    setState(context.state);

    // Новый UUID нужен только при фактическом изменении параметров.
    return { question, scope, use_history };
  }, [owner]);

  const visible =
    state.owner === owner && !sessionSignal.aborted ? state : empty(owner);

  return {
    phase: visible.phase,
    request: visible.request ? copy(visible.request) : null,
    error: visible.error,
    retryAt: visible.retryAt,
    hasAttempt: visible.request !== null,
    send,
    retry,
    recover,
    edit,
  };
}
