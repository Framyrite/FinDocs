import type {
  Chat,
  ChatCreate,
  ChatListParams,
  ChatPage,
  ChatPatch,
} from "../types/api-v1";
import { request } from "./client";
import { isChat, isChatPage } from "./validators-v1";

function chatsPath(workspaceId: string): string {
  return `/v1/workspaces/${encodeURIComponent(workspaceId)}/chats`;
}

function chatPath(workspaceId: string, chatId: string): string {
  return `${chatsPath(workspaceId)}/${encodeURIComponent(chatId)}`;
}

function isWorkspaceChat(
  value: unknown,
  workspaceId: string,
  chatId?: string,
): value is Chat {
  return (
    isChat(value) &&
    value.workspace_id === workspaceId &&
    (chatId === undefined || value.id === chatId)
  );
}

export const chatsApi = {
  listChats(
    workspaceId: string,
    params: ChatListParams = {},
    signal?: AbortSignal,
  ): Promise<ChatPage> {
    // Cursor не разбираем. Порядок чатов задаётся сервером, а не локальным sort.
    const query = new URLSearchParams();

    for (const key of ["limit", "cursor", "status", "q"] as const) {
      const value = params[key];
      if (value !== undefined) query.set(key, String(value));
    }

    const suffix = query.size ? `?${query}` : "";

    return request<ChatPage>(
      `${chatsPath(workspaceId)}${suffix}`,
      { signal },
      (value): value is ChatPage =>
        isChatPage(value) &&
        value.items.every((chat) => chat.workspace_id === workspaceId),
    );
  },

  getChat(
    workspaceId: string,
    chatId: string,
    signal?: AbortSignal,
  ): Promise<Chat> {
    return request<Chat>(
      chatPath(workspaceId, chatId),
      { signal },
      (value): value is Chat => isWorkspaceChat(value, workspaceId, chatId),
    );
  },

  createChat(
    workspaceId: string,
    data: ChatCreate = {},
    signal?: AbortSignal,
  ): Promise<Chat> {
    // Пустой объект позволяет серверу выбрать default-заголовок и title_source.
    const body = data.title === undefined ? {} : { title: data.title };

    return request<Chat>(
      chatsPath(workspaceId),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      },
      (value): value is Chat => isWorkspaceChat(value, workspaceId),
    );
  },

  updateChat(
    workspaceId: string,
    chatId: string,
    data: ChatPatch,
    signal?: AbortSignal,
  ): Promise<Chat> {
    // Передаём известную UI версию. При 409 ничего автоматически не пересохраняем.
    const body = {
      version: data.version,
      ...(data.title !== undefined ? { title: data.title } : {}),
      ...(data.status !== undefined ? { status: data.status } : {}),
    };

    return request<Chat>(
      chatPath(workspaceId, chatId),
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      },
      (value): value is Chat => isWorkspaceChat(value, workspaceId, chatId),
    );
  },

  deleteChat(
    workspaceId: string,
    chatId: string,
    signal?: AbortSignal,
  ): Promise<void> {
    // Подтверждение удаления выполняется в UI; ожидаемый ответ API — 204.
    return request<void>(chatPath(workspaceId, chatId), {
      method: "DELETE",
      signal,
    });
  },
};
