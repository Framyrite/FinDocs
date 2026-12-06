import type {
  MessageListParams,
  MessagePage,
  SourceDetail,
} from "../types/api-v1";
import { request } from "./client";
import { isMessagePage, isSourceDetail } from "./validators-v1";

function messagesPath(workspaceId: string, chatId: string): string {
  return `/v1/workspaces/${encodeURIComponent(workspaceId)}/chats/${encodeURIComponent(chatId)}/messages`;
}

export const messagesApi = {
  listMessages(
    workspaceId: string,
    chatId: string,
    params: MessageListParams = {},
    signal?: AbortSignal,
  ): Promise<MessagePage> {
    // Сервер возвращает страницу последних сообщений, внутри неё seq ASC.
    // Курсор запрашивает более старую страницу; API-метод не меняет порядок.
    const query = new URLSearchParams();

    for (const key of ["limit", "cursor"] as const) {
      const value = params[key];
      if (value !== undefined) query.set(key, String(value));
    }

    const suffix = query.size ? `?${query}` : "";

    return request<MessagePage>(
      `${messagesPath(workspaceId, chatId)}${suffix}`,
      { signal },
      isMessagePage,
    );
  },

  getSource(
    workspaceId: string,
    chatId: string,
    messageId: string,
    sourceId: string,
    signal?: AbortSignal,
  ): Promise<SourceDetail> {
    // Каждый раз обращаемся к серверу: он проверяет доступ и скрытие ответа.
    // Ошибку 410 передаём контроллеру для очистки карточки и обновления истории.
    return request<SourceDetail>(
      `${messagesPath(workspaceId, chatId)}/${encodeURIComponent(messageId)}/sources/${encodeURIComponent(sourceId)}`,
      { signal },
      (value): value is SourceDetail =>
        isSourceDetail(value) && value.id === sourceId,
    );
  },
};
