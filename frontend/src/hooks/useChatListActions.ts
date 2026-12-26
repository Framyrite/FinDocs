import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { chatsApi } from "../api/chats";
import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import type { Chat, ChatPatch } from "../types/api-v1";
import type { ChatActionKind } from "../pages/chats/chat-actions";

interface Options {
  workspaceId: string;
  sessionSignal: AbortSignal;
  writable: boolean;
  canDelete?: boolean;
  onUpdated: (chat: Chat) => void;
  onDeleted: (chatId: string) => void;
  onUnavailable: (chatId: string) => void;
  onConflict: (chatId: string) => void;
  onChanged: () => void;
}
type Dialog = { kind: "rename" | "delete"; chat: Chat };
interface State {
  dialog: Dialog | null;
  busy: boolean;
  busyId: string | null;
  error: string;
  notice: string;
}
const empty = (): State => ({
  dialog: null,
  busy: false,
  busyId: null,
  error: "",
  notice: "",
});

// Действия над неоткрытым чатом не требуют менять выбранную переписку и её draft.
export function useChatListActions(options: Options) {
  const latest = useRef(options);
  useLayoutEffect(() => {
    latest.current = options;
  });
  const active = useRef<{
    controller: AbortController;
    busy: boolean;
    dialog: Dialog | null;
  } | null>(null);
  const [state, setState] = useState(empty);
  useEffect(() => {
    const context = {
      controller: new AbortController(),
      busy: false,
      dialog: null as Dialog | null,
    };
    active.current = context;
    const abort = () => {
      context.controller.abort();
      context.dialog = null;
      setState(empty());
    };
    options.sessionSignal.addEventListener("abort", abort, { once: true });
    if (options.sessionSignal.aborted) abort();
    return () => {
      options.sessionSignal.removeEventListener("abort", abort);
      context.controller.abort();
      context.dialog = null;
      if (active.current === context) active.current = null;
    };
  }, [options.workspaceId, options.sessionSignal]);

  async function mutate(chat: Chat, patch?: ChatPatch) {
    const context = active.current;
    if (
      !context ||
      context.busy ||
      context.controller.signal.aborted ||
      !(patch
        ? latest.current.writable
        : (latest.current.canDelete ?? latest.current.writable)) ||
      chat.workspace_id !== latest.current.workspaceId
    )
      return;
    context.busy = true;
    setState((previous) => ({
      ...previous,
      busy: true,
      busyId: chat.id,
      error: "",
      notice: "",
    }));
    const current = () =>
      active.current === context && !context.controller.signal.aborted;
    try {
      if (patch) {
        const value = await chatsApi.updateChat(
          chat.workspace_id,
          chat.id,
          patch,
          context.controller.signal,
        );
        if (!current()) return;
        latest.current.onUpdated(value);
      } else {
        await chatsApi.deleteChat(
          chat.workspace_id,
          chat.id,
          context.controller.signal,
        );
        if (!current()) return;
        latest.current.onDeleted(chat.id);
      }
      context.dialog = null;
      setState(empty());
      latest.current.onChanged();
    } catch (failure) {
      if (!current()) return;
      if (
        !patch &&
        failure instanceof ApiRequestError &&
        failure.status === 404
      ) {
        context.dialog = null;
        setState(empty());
        latest.current.onDeleted(chat.id);
        latest.current.onChanged();
        return;
      }
      const message = getApiErrorMessage(
        failure,
        "Не удалось изменить чат. Попробуйте снова.",
      );
      const conflict =
        failure instanceof ApiRequestError && failure.status === 409;
      const inaccessible =
        failure instanceof ApiRequestError &&
        [401, 403, 404].includes(failure.status);
      if (conflict || inaccessible) context.dialog = null;
      setState((previous) => ({
        ...previous,
        dialog: context.dialog,
        error: context.dialog ? message : "",
        notice: context.dialog ? "" : message,
      }));
      if (conflict) {
        latest.current.onConflict(chat.id);
        latest.current.onChanged();
      }
      if (inaccessible) {
        latest.current.onUnavailable(chat.id);
        latest.current.onChanged();
      }
    } finally {
      context.busy = false;
      if (current())
        setState((previous) => ({ ...previous, busy: false, busyId: null }));
    }
  }

  function open(chat: Chat, kind: ChatActionKind) {
    const context = active.current;
    if (
      !context ||
      context.busy ||
      context.dialog ||
      context.controller.signal.aborted ||
      !(kind === "delete"
        ? (latest.current.canDelete ?? latest.current.writable)
        : latest.current.writable) ||
      chat.workspace_id !== latest.current.workspaceId
    )
      return;
    if (kind === "rename" && chat.status === "archived") return;
    if (kind === "archive") {
      void mutate(chat, {
        version: chat.version,
        status: chat.status === "active" ? "archived" : "active",
      });
    } else {
      context.dialog = { chat: { ...chat }, kind };
      setState({ ...empty(), dialog: context.dialog });
    }
  }
  function cancel() {
    const context = active.current;
    if (!context || context.busy) return;
    context.dialog = null;
    setState(empty());
  }
  function confirm(title: string) {
    const target = active.current?.dialog;
    if (target)
      void mutate(
        target.chat,
        target.kind === "rename"
          ? { title, version: target.chat.version }
          : undefined,
      );
  }
  const visible = options.sessionSignal.aborted ? empty() : state;
  return { ...visible, open, cancel, confirm };
}
