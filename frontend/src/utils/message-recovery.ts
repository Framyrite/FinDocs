import { copyScope } from "./message-scope";
import type { AssistantMessage, Message, MessageCreate } from "../types/api-v1";

// Восстанавливаем fingerprint только из связанной серверной пары, без браузерного хранения.
export function recoverMessageRequest(
  messages: Message[],
  answer: AssistantMessage,
): MessageCreate | null {
  if (answer.redacted || answer.generation_status === "completed") return null;
  const user = messages.find((item) => item.id === answer.reply_to_id);
  if (
    !user ||
    user.role !== "user" ||
    user.seq + 1 !== answer.seq ||
    !user.client_message_id
  )
    return null;
  return {
    client_message_id: user.client_message_id,
    question: user.content,
    scope: copyScope(user.scope),
    use_history: user.use_history,
  };
}

export function missingRecoveryQuestion(messages: Message[]): boolean {
  const ids = new Set(
    messages.filter((item) => item.role === "user").map((item) => item.id),
  );
  return messages.some(
    (item) =>
      item.role === "assistant" &&
      !item.redacted &&
      item.generation_status !== "completed" &&
      !ids.has(item.reply_to_id),
  );
}
