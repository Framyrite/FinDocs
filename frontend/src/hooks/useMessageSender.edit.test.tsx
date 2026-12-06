import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import fixture from "../../../qa/contracts/fixtures/message_exchange.json";
import { messagesApi } from "../api/messages";
import { ApiNetworkError } from "../api/errors";
import type { MessageDraft, MessageExchange } from "../types/api-v1";
import { useMessageSender } from "./useMessageSender";
vi.mock("../api/messages", () => ({ messagesApi: { createMessage: vi.fn() } }));
const exchange = fixture as MessageExchange;
const draft: MessageDraft = {
  question: "  Проверочный вопрос  ",
  scope: { type: "documents", document_ids: ["doc-a"] },
  use_history: true,
};
function mount() {
  const initialProps = {
    workspaceId: exchange.chat.workspace_id,
    chatId: exchange.chat.id,
    sessionSignal: new AbortController().signal,
    canSend: true,
    generating: false,
    onExchange: vi.fn(),
    onRefresh: vi.fn(),
  };
  return {
    ...renderHook((props) => useMessageSender(props), { initialProps }),
    initialProps,
  };
}
function send(
  result: { current: ReturnType<typeof useMessageSender> },
  value = draft,
) {
  act(() => {
    result.current.send(value);
  });
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(messagesApi.createMessage).mockResolvedValue(exchange);
});
afterEach(cleanup);

it("редактирование без изменения параметров сохраняет исходный UUID", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const { result } = mount();
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("retryable"));
  const original = structuredClone(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2],
  );
  let editing: MessageDraft | null = null;
  act(() => {
    editing = result.current.edit();
  });
  expect(editing).not.toBeNull();
  send(result, editing!);
  await waitFor(() => expect(result.current.phase).toBe("idle"));
  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
    original,
  );
});
it("известный pending не позволяет отбросить ключ через редактирование", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const { result, rerender, initialProps } = mount();
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("retryable"));
  rerender({ ...initialProps, generating: true });
  act(() => {
    expect(result.current.edit()).toBeNull();
  });
  expect(result.current.hasAttempt).toBe(true);
});

it("изменение порядка ID и крайних пробелов не создаёт новый запрос", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const { result } = mount();
  send(result, {
    ...draft,
    scope: { type: "documents", document_ids: ["a", "b"] },
  });
  await waitFor(() => expect(result.current.phase).toBe("retryable"));
  const original = structuredClone(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2],
  );
  act(() => {
    result.current.edit();
  });
  send(result, {
    ...draft,
    question: ` ${draft.question} `,
    scope: { type: "documents", document_ids: ["b", "a"] },
  });
  await waitFor(() => expect(result.current.phase).toBe("idle"));
  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
    original,
  );
});
it.each(["scope", "history"])(
  "изменение %s после редактирования получает новый UUID",
  async (field) => {
    vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
      new ApiNetworkError(new TypeError()),
    );
    const { result } = mount();
    send(result);
    await waitFor(() => expect(result.current.phase).toBe("retryable"));
    const original = vi.mocked(messagesApi.createMessage).mock.calls[0][2]
      .client_message_id;
    act(() => {
      result.current.edit();
    });
    send(
      result,
      field === "scope"
        ? { ...draft, scope: { type: "workspace" } }
        : { ...draft, use_history: false },
    );
    await waitFor(() => expect(result.current.phase).toBe("idle"));
    expect(
      vi.mocked(messagesApi.createMessage).mock.calls[1][2].client_message_id,
    ).not.toBe(original);
  },
);
it("смена чата удаляет ключ, сохранённый во время редактирования", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const { result, rerender, initialProps } = mount();
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("retryable"));
  const original = vi.mocked(messagesApi.createMessage).mock.calls[0][2]
    .client_message_id;
  act(() => {
    result.current.edit();
  });
  rerender({ ...initialProps, chatId: "another" });
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("idle"));
  expect(
    vi.mocked(messagesApi.createMessage).mock.calls[1][2].client_message_id,
  ).not.toBe(original);
});
