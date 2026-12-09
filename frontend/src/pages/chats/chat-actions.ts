import type { Chat } from "../../types/api-v1";

export type ChatActionKind = "rename" | "archive" | "delete";
export interface SelectedChatActions {
  chatId: string;
  request: (kind: ChatActionKind) => void;
  apply: (chat: Chat) => void;
  refresh: () => void;
  unavailable: () => void;
}
export interface SelectedChatState {
  chatId: string;
  chat: Chat | null;
  blocked: boolean;
  busy: boolean;
  dialogOpen: boolean;
}
