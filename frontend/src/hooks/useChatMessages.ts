import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { missingRecoveryQuestion } from "../utils/message-recovery";
import { messagesApi } from "../api/messages";
import {
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "../api/errors";
import type { Message } from "../types/api-v1";

interface Identity {
  workspaceId: string | null;
  chatId: string | null;
  sessionSignal: AbortSignal;
}

interface Scope extends Identity {
  limit: number;
}

interface HistoryState {
  scope: Scope;
  revision: number;
  messages: Message[];
  nextCursor: string | null;
  isLoading: boolean;
  isLoadingOlder: boolean;
  error: string | null;
  olderError: string | null;
}

interface Context {
  scope: Scope;
  revision: number;
  controller: AbortController;
  busy: boolean;
  state: HistoryState;
  cursors: Set<string>;
  loadPage: (cursor?: string) => Promise<void>;
}

function emptyState(
  scope: Scope,
  revision: number,
  loading: boolean,
): HistoryState {
  return {
    scope,
    revision,
    messages: [],
    nextCursor: null,
    isLoading: loading,
    isLoadingOlder: false,
    error: null,
    olderError: null,
  };
}

function protect(message: Message, hiddenIds: Set<string>): Message {
  return message.role === "assistant" &&
    hiddenIds.has(message.id) &&
    !message.redacted
    ? { ...message, redacted: true, content: "", sources: [] }
    : message;
}

function mergeMessages(
  current: Message[],
  incoming: Message[],
  hiddenIds: Set<string>,
): Message[] {
  for (const message of incoming) {
    if (message.role === "assistant" && message.redacted)
      hiddenIds.add(message.id);
  }

  const messages = new Map(current.map((message) => [message.id, message]));
  const positions = new Map(
    current.map((message) => [message.seq, message.id]),
  );

  for (const message of incoming) {
    const previous = messages.get(message.id);
    const occupied = positions.get(message.seq);

    if (
      (previous &&
        (previous.seq !== message.seq || previous.role !== message.role)) ||
      (occupied !== undefined && occupied !== message.id)
    )
      throw new ApiResponseError(200);

    // Запросы истории идут последовательно: более позднее чтение может обновить pending.
    messages.set(message.id, message);
    positions.set(message.seq, message.id);
  }

  // seq задаёт сервер. Даты и Unicode-координаты для порядка не используем.
  return [...messages.values()]
    .map((message) => protect(message, hiddenIds))
    .sort((a, b) => a.seq - b.seq);
}

export function useChatMessages(
  workspaceId: string | null,
  chatId: string | null,
  sessionSignal: AbortSignal,
  limit = 30,
) {
  const identity = useMemo<Identity>(
    () => ({ workspaceId, chatId, sessionSignal }),
    [workspaceId, chatId, sessionSignal],
  );

  const scope = useMemo<Scope>(
    () => ({ ...identity, limit }),
    [identity, limit],
  );

  const privacy = useRef<{
    identity: Identity;
    hiddenIds: Set<string>;
    receipts: Map<string, { epoch: number; message: Message }>;
    epoch: number;
    unavailable: boolean;
  } | null>(null);
  const owner = useRef(scope);
  const alive = useRef(false);

  useLayoutEffect(() => {
    owner.current = scope;
    alive.current = true;

    // Скрытие сохраняется при reload и смене размера страницы в том же чате.
    if (privacy.current?.identity !== identity) {
      privacy.current = {
        identity,
        hiddenIds: new Set(),
        receipts: new Map(),
        epoch: 0,
        unavailable: false,
      };
    }

    return () => {
      alive.current = false;
    };
  }, [scope, identity]);

  const active = useRef<Context | null>(null);
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState(() =>
    emptyState(
      scope,
      0,
      Boolean(workspaceId && chatId) && !sessionSignal.aborted,
    ),
  );

  useEffect(() => {
    const workspace = scope.workspaceId;
    const chat = scope.chatId;

    if (!workspace || !chat || scope.sessionSignal.aborted) return;

    const protection = privacy.current;
    if (protection?.identity !== identity) return;

    const hiddenIds = protection.hiddenIds;
    const controller = new AbortController();
    const context: Context = {
      scope,
      revision,
      controller,
      busy: false,
      state: emptyState(scope, revision, true),
      cursors: new Set(),
      loadPage: async () => {},
    };

    active.current = context;

    const isCurrent = () =>
      active.current === context &&
      owner.current === scope &&
      !controller.signal.aborted &&
      !scope.sessionSignal.aborted;

    const publish = (change: Partial<HistoryState>) => {
      if (!isCurrent()) return;

      context.state = { ...context.state, ...change };
      setState(context.state);
    };

    const onAbort = () => {
      controller.abort();
      hiddenIds.clear();

      protection.receipts.clear();
      if (active.current === context) {
        active.current = null;
        setState(emptyState(scope, revision, false));
      }
    };

    scope.sessionSignal.addEventListener("abort", onAbort, { once: true });

    context.loadPage = async (cursor?: string) => {
      if (!isCurrent() || context.busy) return;

      context.busy = true;
      const older = cursor !== undefined;

      if (older) publish({ isLoadingOlder: true, olderError: null });
      else {
        const received = [...protection.receipts.values()].map(
          (item) => item.message,
        );
        publish({
          ...emptyState(scope, revision, received.length === 0),
          messages: mergeMessages([], received, hiddenIds),
        });
      }
      const started = protection.epoch;
      try {
        const page = await messagesApi.listMessages(
          workspace,
          chat,
          { limit: scope.limit, ...(older ? { cursor } : {}) },
          controller.signal,
        );

        if (!isCurrent()) return;
        if (page.next_cursor !== null && context.cursors.has(page.next_cursor))
          throw new ApiResponseError(200);
        if (cursor !== undefined) context.cursors.add(cursor);

        let messages = mergeMessages(
          older ? context.state.messages : [],
          page.items,
          hiddenIds,
        );

        // POST мог завершиться после начала GET. Более старое чтение не отменяет его результат.
        const received = [...protection.receipts.values()];
        messages = mergeMessages(
          messages,
          received
            .filter((item) => item.epoch > started)
            .map((item) => item.message),
          hiddenIds,
        );
        for (const [id, item] of protection.receipts) {
          if (item.epoch <= started) protection.receipts.delete(id);
          else
            protection.receipts.set(id, {
              ...item,
              message: protect(item.message, hiddenIds),
            });
        }
        protection.unavailable = false;
        publish({
          messages,
          nextCursor: page.next_cursor,
          isLoading: false,
          isLoadingOlder: false,
          error: null,
          olderError: null,
        });
      } catch (error) {
        if (!isCurrent()) return;

        if (
          older &&
          error instanceof ApiRequestError &&
          error.status === 400 &&
          error.code === "invalid_cursor"
        ) {
          context.busy = false;
          await context.loadPage();
          return;
        }

        const message = getApiErrorMessage(
          error,
          older
            ? "Не удалось загрузить более старые сообщения. Попробуйте снова."
            : "Не удалось загрузить историю чата. Попробуйте снова.",
        );

        // Непроверенная структура или потеря доступа не оставляют прежний текст в UI.
        if (
          error instanceof ApiResponseError ||
          (error instanceof ApiRequestError &&
            [401, 403, 404].includes(error.status))
        ) {
          protection.receipts.clear();
          protection.unavailable = true;
          publish({ ...emptyState(scope, revision, false), error: message });
        } else {
          publish({
            isLoading: false,
            isLoadingOlder: false,
            ...(older || context.state.messages.length
              ? { olderError: message }
              : { error: message }),
          });
        }
      } finally {
        if (isCurrent()) context.busy = false;
      }
      // POST не повторяем автоматически. Читаем недостающий вопрос по курсору,
      // чтобы ручной повтор использовал его исходный ключ и fingerprint.
      if (
        isCurrent() &&
        !context.state.error &&
        !context.state.olderError &&
        context.state.nextCursor !== null &&
        missingRecoveryQuestion(context.state.messages)
      )
        await context.loadPage(context.state.nextCursor);
    };

    void context.loadPage();

    return () => {
      scope.sessionSignal.removeEventListener("abort", onAbort);
      controller.abort();

      if (active.current === context) active.current = null;
    };
  }, [scope, revision, identity]);

  const receive = useCallback(
    (incoming: Message[]): boolean => {
      const protection = privacy.current;
      if (
        !alive.current ||
        !identity.workspaceId ||
        !identity.chatId ||
        identity.sessionSignal.aborted ||
        protection?.identity !== identity ||
        protection.unavailable
      )
        return false;
      const context = active.current;
      const previous =
        context &&
        context.scope === owner.current &&
        !context.controller.signal.aborted
          ? context.state.messages
          : [...protection.receipts.values()].map((item) => item.message);
      const messages = mergeMessages(previous, incoming, protection.hiddenIds);
      const epoch = ++protection.epoch;
      for (const message of incoming)
        protection.receipts.set(message.id, {
          epoch,
          message: protect(message, protection.hiddenIds),
        });
      if (
        context &&
        context.scope === owner.current &&
        !context.controller.signal.aborted
      ) {
        context.state = {
          ...context.state,
          messages,
          isLoading: false,
          error: null,
        };
        setState(context.state);
      }
      return true;
    },
    [identity],
  );

  const loadOlder = useCallback(async () => {
    const context = active.current;

    if (
      context?.scope !== scope ||
      context.revision !== revision ||
      owner.current !== scope ||
      context.state.nextCursor === null
    )
      return;

    await context.loadPage(context.state.nextCursor);
  }, [scope, revision]);

  const reload = useCallback(() => {
    const context = active.current;

    if (
      context?.scope !== scope ||
      owner.current !== scope ||
      scope.sessionSignal.aborted
    )
      return;

    context.controller.abort();
    active.current = null;
    setRevision((value) => value + 1);
  }, [scope]);

  const redact = useCallback(
    (messageId: string) => {
      const protection = privacy.current;

      if (
        !messageId ||
        !alive.current ||
        identity.sessionSignal.aborted ||
        protection?.identity !== identity
      )
        return;

      // 410 остаётся значимым во время reload и после него. Вопрос не скрываем.
      protection.hiddenIds.add(messageId);

      for (const [id, item] of protection.receipts) {
        protection.receipts.set(id, {
          ...item,
          message: protect(item.message, protection.hiddenIds),
        });
      }
      const context = active.current;

      if (
        !context ||
        context.scope !== owner.current ||
        context.controller.signal.aborted
      )
        return;

      context.state = {
        ...context.state,
        messages: context.state.messages.map((message) =>
          protect(message, protection.hiddenIds),
        ),
      };
      setState(context.state);
    },
    [identity],
  );

  const visible =
    state.scope === scope &&
    state.revision === revision &&
    !sessionSignal.aborted
      ? state
      : emptyState(
          scope,
          revision,
          Boolean(workspaceId && chatId) && !sessionSignal.aborted,
        );

  return {
    messages: visible.messages,
    nextCursor: visible.nextCursor,
    hasOlder: visible.nextCursor !== null,
    isLoading: visible.isLoading,
    isLoadingOlder: visible.isLoadingOlder,
    error: visible.error,
    olderError: visible.olderError,
    isRecovering:
      visible.nextCursor !== null && missingRecoveryQuestion(visible.messages),
    loadOlder,
    receive,
    reload,
    redact,
  };
}
