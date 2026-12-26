import { expect, it } from "vitest";
import { copyScope, sameScope } from "./message-scope";
import { recoverMessageRequest } from "./message-recovery";
import type { Message, AssistantMessage } from "../types/api-v1";
import messages from "../../../qa/contracts/fixtures/message_page.json";
it("повтор папочного scope сохраняет флаг вложенности и исходные ID", () => {
  const scope = {
    type: "folders" as const,
    folder_ids: ["b", "a"],
    include_subfolders: true,
  };
  const copy = copyScope(scope);
  expect(copy).toEqual(scope);
  expect(copy).not.toBe(scope);
  expect(sameScope(copy, { ...scope, folder_ids: ["a", "b"] })).toBe(true);
  expect(sameScope(copy, { ...scope, include_subfolders: false })).toBe(false);
});
it("восстанавливает folders fingerprint из серверной пары pending", () => {
  const user = messages.items.find((item) => item.role === "user")!;
  const answer = messages.items.find((item) => item.role === "assistant")!;
  const scope = {
    type: "folders" as const,
    folder_ids: ["f"],
    include_subfolders: true,
  };
  const question = {
    ...user,
    role: "user" as const,
    scope,
    client_message_id: "retry-id",
  };
  const response = {
    ...answer,
    role: "assistant",
    reply_to_id: user.id,
    seq: user.seq + 1,
    redacted: false,
    generation_status: "pending",
  } as AssistantMessage;
  expect(
    recoverMessageRequest([question as Message, response], response),
  ).toMatchObject({
    scope,
    client_message_id: "retry-id",
    question: user.content,
  });
});
