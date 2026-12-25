import { useCallback, useSyncExternalStore } from "react";
import type { ChatScope } from "../pages/chats/ChatScopeSelector";

type Store = {
  workspace: string | null;
  values: Map<string, ChatScope>;
  listeners: Set<() => void>;
};
const stores = new WeakMap<AbortSignal, Store>();

function getStore(signal: AbortSignal): Store {
  let store = stores.get(signal);
  if (!store) {
    store = { workspace: null, values: new Map(), listeners: new Set() };
    const current = store;
    stores.set(signal, current);
    signal.addEventListener(
      "abort",
      () => {
        current.values.clear();
        for (const listener of current.listeners) listener();
        stores.delete(signal);
      },
      { once: true },
    );
  }
  return store;
}

export function useChatScope(
  signal: AbortSignal | null,
  workspaceId: string | null,
  chatId: string | null,
): [ChatScope | null, (scope: ChatScope | null) => void] {
  const subscribe = useCallback(
    (listener: () => void) => {
      if (!signal || signal.aborted) return () => {};
      const store = getStore(signal);
      if (store.workspace !== workspaceId) {
        store.values.clear();
        store.workspace = workspaceId;
        for (const notify of store.listeners) notify();
      }
      store.listeners.add(listener);
      return () => {
        store.listeners.delete(listener);
      };
    },
    [signal, workspaceId],
  );
  const snapshot = useCallback(() => {
    if (!signal || signal.aborted || !workspaceId || !chatId) return null;
    const store = stores.get(signal);
    return store?.workspace === workspaceId
      ? (store.values.get(chatId) ?? null)
      : null;
  }, [signal, workspaceId, chatId]);
  const scope = useSyncExternalStore(subscribe, snapshot, () => null);
  const setScope = useCallback(
    (value: ChatScope | null) => {
      if (!signal || signal.aborted || !workspaceId || !chatId) return;
      const store = stores.get(signal);
      if (!store || store.workspace !== workspaceId) return;
      if (value === null) store.values.delete(chatId);
      else store.values.set(chatId, value);
      for (const listener of store.listeners) listener();
    },
    [signal, workspaceId, chatId],
  );
  return [scope, setScope];
}
