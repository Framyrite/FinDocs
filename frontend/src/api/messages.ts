import type {
  MessageListParams,
  MessagePage,
  SourceDetail,
  MessageCreate,
  MessageExchange,
} from "../types/api-v1";
import { request } from "./client";
import {
  isMessageExchange,
  isMessagePage,
  isSourceDetail,
} from "./validators-v1";

function messagesPath(workspaceId: string, chatId: string): string {
  return `/v1/workspaces/${encodeURIComponent(workspaceId)}/chats/${encodeURIComponent(chatId)}/messages`;
}

export const messagesApi = {
  createMessage(
    workspaceId: string,
    chatId: string,
    data: MessageCreate,
    signal?: AbortSignal,
  ): Promise<MessageExchange> {
    // Передаём только контрактные поля и не меняем fingerprint при повторе.
    const body = {
      client_message_id: data.client_message_id,
      question: data.question.trim(),
      scope:
        data.scope.type === "workspace"
          ? { type: "workspace" as const }
          : {
              type: "documents" as const,
              document_ids: [...data.scope.document_ids],
            },
      use_history: data.use_history,
    };

    return request<MessageExchange>(
      messagesPath(workspaceId, chatId),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      },
      (value): value is MessageExchange => {
        if (
          !isMessageExchange(value) ||
          value.chat.id !== chatId ||
          value.chat.workspace_id !== workspaceId ||
          value.user_message.client_message_id !== body.client_message_id ||
          value.user_message.content !== body.question ||
          value.user_message.use_history !== body.use_history
        )
          return false;

        const returned = value.user_message.scope;

        if (body.scope.type === "workspace")
          return returned.type === "workspace";

        const expected = [...body.scope.document_ids].sort();

        return (
          returned.type === "documents" &&
          returned.document_ids.length === body.scope.document_ids.length &&
          [...returned.document_ids]
            .sort()
            .every((id, index) => id === expected[index])
        );
      },
    );
  },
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
