import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import exchangeFixture from "../../../qa/contracts/fixtures/message_exchange.json";
import { messagesApi } from "../api/messages";
import {
  ApiNetworkError,
  ApiRequestError,
  ApiResponseError,
} from "../api/errors";
import type { MessageDraft, MessageExchange } from "../types/api-v1";
import { useMessageSender } from "./useMessageSender";

vi.mock("../api/messages", () => ({
  messagesApi: { createMessage: vi.fn() },
}));

const exchange = exchangeFixture as MessageExchange;
const received = vi.fn();
const refresh = vi.fn();

const draft: MessageDraft = {
  question: "  Проверочный вопрос  ",
  scope: { type: "documents", document_ids: ["doc-a"] },
  use_history: true,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function mount(
  overrides: Partial<Parameters<typeof useMessageSender>[0]> = {},
) {
  const session = new AbortController();

  const initialProps = {
    workspaceId: exchange.chat.workspace_id,
    chatId: exchange.chat.id,
    sessionSignal: session.signal,
    canSend: true,
    generating: false,
    onExchange: received,
    onRefresh: refresh,
    ...overrides,
  };

  return {
    ...renderHook((props) => useMessageSender(props), { initialProps }),
    initialProps,
    session,
  };
}

function send(
  result: { current: ReturnType<typeof useMessageSender> },
  value = draft,
) {
  let accepted = false;
  act(() => {
    accepted = result.current.send(value);
  });
  return accepted;
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(messagesApi.createMessage).mockResolvedValue(exchange);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("принимает вопрос сразу, trim выполняет до отправки и использует серверную пару", async () => {
  const pending = deferred<MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);

  const { result } = mount();

  expect(send(result)).toBe(true);
  expect(result.current.phase).toBe("sending");
  expect(messagesApi.createMessage).toHaveBeenCalledWith(
    exchange.chat.workspace_id,
    exchange.chat.id,
    {
      question: "Проверочный вопрос",
      scope: draft.scope,
      use_history: true,
      client_message_id: expect.any(String),
    },
    expect.any(AbortSignal),
  );

  await act(async () => pending.resolve(exchange));

  expect(received).toHaveBeenCalledWith(exchange);
  expect(result.current.phase).toBe("idle");
  expect(result.current.request).toBeNull();
  expect(refresh).toHaveBeenCalledTimes(1);
});

it("повторное нажатие во время POST не создаёт ещё один запрос", async () => {
  const pending = deferred<MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);

  const { result } = mount();

  expect(send(result)).toBe(true);
  expect(send(result)).toBe(false);

  act(() => {
    expect(result.current.retry()).toBe(false);
    expect(result.current.edit()).toBeNull();
  });

  expect(messagesApi.createMessage).toHaveBeenCalledTimes(1);
});

it.each(["network", "response", "503", "504", "500"])(
  "после %s повторяет тот же UUID и весь исходный fingerprint",
  async (failure) => {
    const error =
      failure === "network"
        ? new ApiNetworkError(new TypeError())
        : failure === "response"
          ? new ApiResponseError(200)
          : new ApiRequestError(Number(failure), "Сбой сервера");

    vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(error);

    const { result } = mount();
    send(result);

    await waitFor(() => expect(result.current.phase).toBe("retryable"));

    const original = structuredClone(
      vi.mocked(messagesApi.createMessage).mock.calls[0][2],
    );

    act(() => {
      expect(result.current.retry()).toBe(true);
    });

    await waitFor(() => expect(result.current.phase).toBe("idle"));

    expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
      original,
    );
  },
);

it("изменение переданного массива не меняет сохранённый запрос", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const documents = ["doc-a"];
  const { result } = mount();

  send(result, {
    ...draft,
    scope: { type: "documents", document_ids: documents },
  });
  documents.push("doc-b");

  await waitFor(() => expect(result.current.phase).toBe("retryable"));

  const exposed = result.current.request!;
  if (exposed.scope.type === "documents")
    exposed.scope.document_ids.push("doc-c");

  act(() => {
    result.current.retry();
  });
  await waitFor(() => expect(result.current.phase).toBe("idle"));

  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2].scope).toEqual({
    type: "documents",
    document_ids: ["doc-a"],
  });
});

it.each(["message_in_progress", "chat_busy", "rate_limited"])(
  "%s соблюдает время ожидания и не повторяет POST автоматически",
  async (code) => {
    let now = 100000;
    vi.spyOn(Date, "now").mockImplementation(() => now);

    vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
      new ApiRequestError(
        code === "rate_limited" ? 429 : 409,
        code,
        "Подождите.",
        { code, retryAfterSeconds: 8 },
      ),
    );

    const { result, rerender, initialProps } = mount();
    send(result);

    await waitFor(() => expect(result.current.phase).toBe("waiting"));

    expect(result.current.retryAt).toBe(108000);

    act(() => {
      expect(result.current.retry()).toBe(false);
    });

    now = 108000;
    expect(messagesApi.createMessage).toHaveBeenCalledTimes(1);

    rerender({ ...initialProps, generating: true });

    act(() => {
      expect(result.current.retry()).toBe(true);
    });
    await waitFor(() => expect(result.current.phase).toBe("idle"));

    expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
      vi.mocked(messagesApi.createMessage).mock.calls[0][2],
    );
  },
);

it.each(["scope_empty", "scope_invalid", "idempotency_mismatch"])(
  "422 %s требует исправления вместо повтора",
  async (code) => {
    vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
      new ApiRequestError(422, code, "Исправьте вопрос.", { code }),
    );

    const { result } = mount();
    send(result);
    await waitFor(() => expect(result.current.phase).toBe("blocked"));

    act(() => {
      expect(result.current.retry()).toBe(false);
    });

    let restored: MessageDraft | null = null;
    act(() => {
      restored = result.current.edit();
    });

    expect(restored).toEqual({ ...draft, question: draft.question.trim() });
    expect(result.current.phase).toBe("idle");
  },
);

it("изменённый вопрос получает новый UUID после явного редактирования", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const { result } = mount();
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("retryable"));

  const old = vi.mocked(messagesApi.createMessage).mock.calls[0][2]
    .client_message_id;

  act(() => {
    result.current.edit();
  });
  send(result, { ...draft, question: "Другой вопрос" });

  await waitFor(() => expect(result.current.phase).toBe("idle"));

  expect(
    vi.mocked(messagesApi.createMessage).mock.calls[1][2].client_message_id,
  ).not.toBe(old);
});

it("context_changed сохраняет исходный запрос для явного повтора", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiRequestError(409, "context_changed", "Документы изменились.", {
      code: "context_changed",
    }),
  );

  const { result } = mount();
  send(result);
  await waitFor(() => expect(result.current.phase).toBe("retryable"));

  expect(result.current.error).toBe("Документы изменились.");
  expect(received).not.toHaveBeenCalled();
});

it.each(["pending", "failed"] as const)(
  "успешный HTTP с %s не освобождает исходный запрос",
  async (generation_status) => {
    const response: MessageExchange = {
      ...exchange,
      assistant_message: {
        ...exchange.assistant_message,
        generation_status,
        status: null,
        content: "",
        sources: [],
        error:
          generation_status === "failed"
            ? { code: "llm_timeout", message: "Таймаут" }
            : null,
      },
    };

    vi.mocked(messagesApi.createMessage).mockResolvedValue(response);

    const { result } = mount();
    send(result);

    await waitFor(() =>
      expect(result.current.phase).toBe(
        generation_status === "pending" ? "waiting" : "retryable",
      ),
    );
    expect(result.current.hasAttempt).toBe(true);
  },
);

it.each(
  [
    { ...draft, question: "  " },
    { ...draft, question: "я".repeat(2001) },
    { ...draft, scope: null },
    { ...draft, scope: { type: "documents", document_ids: [] } },
    { ...draft, scope: { type: "documents", document_ids: ["a", "a"] } },
    {
      ...draft,
      scope: {
        type: "documents",
        document_ids: Array.from({ length: 101 }, (_, index) => String(index)),
      },
    },
    { ...draft, scope: { type: "folders", folder_ids: ["a"] } },
  ].map((value) => ({ value })),
)(
  "не отправляет пустой, слишком длинный вопрос или некорректный scope",
  ({ value }) => {
    const { result } = mount();

    expect(send(result, value as MessageDraft)).toBe(false);
    expect(result.current.error).toBeTruthy();
    expect(messagesApi.createMessage).not.toHaveBeenCalled();
  },
);

it("считает длину вопроса по Unicode code points", async () => {
  const { result } = mount();

  expect(
    send(result, {
      ...draft,
      question: String.fromCodePoint(0x1f600).repeat(2000),
    }),
  ).toBe(true);

  await waitFor(() => expect(result.current.phase).toBe("idle"));
});

it.each([{ canSend: false }, { generating: true }])(
  "блокирует новый вопрос при недоступности записи или текущей генерации",
  (options) => {
    const { result } = mount(options);

    expect(send(result)).toBe(false);
    expect(messagesApi.createMessage).not.toHaveBeenCalled();
  },
);

it.each(["chat", "workspace", "session"])(
  "смена %s отменяет POST и игнорирует старый ответ",
  async (change) => {
    const pending = deferred<MessageExchange>();
    vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);

    const { result, rerender, initialProps } = mount();
    send(result);

    const signal = vi.mocked(messagesApi.createMessage).mock.calls[0][3];

    rerender({
      ...initialProps,
      ...(change === "chat"
        ? { chatId: "other" }
        : change === "workspace"
          ? { workspaceId: "other" }
          : { sessionSignal: new AbortController().signal }),
    });

    expect(signal?.aborted).toBe(true);
    expect(result.current.request).toBeNull();

    await act(async () => pending.resolve(exchange));

    expect(received).not.toHaveBeenCalled();
    expect(refresh).not.toHaveBeenCalled();
  },
);

it("logout и размонтирование не оставляют действующих обработчиков", async () => {
  const pending = deferred<MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);

  const { result, session, unmount } = mount();
  send(result);

  const retry = result.current.retry;
  const sendOld = result.current.send;

  act(() => session.abort());
  expect(result.current.request).toBeNull();

  unmount();
  await act(async () => pending.resolve(exchange));

  act(() => {
    expect(retry()).toBe(false);
    expect(sendOld(draft)).toBe(false);
  });

  expect(received).not.toHaveBeenCalled();
});
