import { StrictMode } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import exchange from "../../../qa/contracts/fixtures/message_exchange.json";
import { messagesApi } from "../api/messages";
import {
  ApiNetworkError,
  ApiRequestError,
  ApiResponseError,
} from "../api/errors";
import type {
  AssistantMessage,
  Message,
  MessagePage,
  UserMessage,
} from "../types/api-v1";
import { useChatMessages } from "./useChatMessages";

vi.mock("../api/messages", () => ({
  messagesApi: { listMessages: vi.fn() },
}));

const workspaceId = exchange.chat.workspace_id;
const chatId = exchange.chat.id;

function user(seq = 5): UserMessage {
  return { ...(exchange.user_message as UserMessage), id: `user-${seq}`, seq };
}

function answer(seq = 6): AssistantMessage {
  return {
    ...(exchange.assistant_message as AssistantMessage),
    id: `answer-${seq}`,
    seq,
    reply_to_id: `user-${seq - 1}`,
  };
}

function page(
  items: Message[] = [user(), answer()],
  next_cursor: string | null = null,
): MessagePage {
  return { items, next_cursor };
}

function deferred<T>() {
  let resolve!: (value: T) => void;

  const promise = new Promise<T>((done) => {
    resolve = done;
  });

  return { promise, resolve };
}

function mount() {
  const session = new AbortController();
  const initialProps = {
    workspaceId: workspaceId as string | null,
    chatId: chatId as string | null,
    signal: session.signal,
    limit: 30,
  };

  const hook = renderHook(
    (props: typeof initialProps) =>
      useChatMessages(
        props.workspaceId,
        props.chatId,
        props.signal,
        props.limit,
      ),
    { initialProps },
  );

  return { ...hook, session, initialProps };
}

async function loaded(result: { current: ReturnType<typeof useChatMessages> }) {
  await waitFor(() => expect(result.current.isLoading).toBe(false));
}

function hidden(
  result: { current: ReturnType<typeof useChatMessages> },
  id = "answer-6",
) {
  expect(
    result.current.messages.find((message) => message.id === id),
  ).toMatchObject({ redacted: true, content: "", sources: [] });
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(messagesApi.listMessages).mockResolvedValue(page());
});

afterEach(cleanup);

it("загружает последнюю страницу истории без курсора", async () => {
  const { result } = mount();

  expect(result.current.isLoading).toBe(true);
  await loaded(result);

  expect(result.current.messages.map((message) => message.seq)).toEqual([5, 6]);
  expect(result.current.hasOlder).toBe(false);
  expect(messagesApi.listMessages).toHaveBeenCalledWith(
    workspaceId,
    chatId,
    { limit: 30 },
    expect.any(AbortSignal),
  );
});

it("старые страницы добавляются перед новыми без дублей и с порядком seq ASC", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older+/=="))
    .mockResolvedValueOnce(page([user(1), answer(2), user()]));

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(result.current.messages.map((message) => message.seq)).toEqual([
    1, 2, 5, 6,
  ]);
  expect(result.current.hasOlder).toBe(false);
  expect(vi.mocked(messagesApi.listMessages).mock.calls[1][2]?.cursor).toBe(
    "older+/==",
  );
});

it("пересекающееся сообщение pending обновляется более поздним чтением сервера", async () => {
  const pending: AssistantMessage = {
    ...answer(),
    generation_status: "pending",
    status: null,
    content: "",
    sources: [],
  };

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), pending], "older"))
    .mockResolvedValueOnce(page([answer(2), answer()]));

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(
    result.current.messages.find((message) => message.id === "answer-6"),
  ).toEqual(answer());
});

it("страница может начинаться ответом на вопрос из ещё не загруженной страницы", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValueOnce(
    page([answer()], "older"),
  );

  const { result } = mount();
  await loaded(result);

  expect(result.current.messages).toEqual([answer()]);
  expect(result.current.hasOlder).toBe(true);
});

it("не создаёт параллельные запросы старой страницы", async () => {
  const old = deferred<MessagePage>();

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older"))
    .mockReturnValueOnce(old.promise);

  const { result } = mount();
  await loaded(result);

  let pending!: Promise<void>;

  act(() => {
    pending = result.current.loadOlder();
    void result.current.loadOlder();
  });

  expect(result.current.isLoadingOlder).toBe(true);
  expect(messagesApi.listMessages).toHaveBeenCalledTimes(2);

  await act(async () => {
    old.resolve(page([user(1), answer(2)]));
    await pending;
  });

  expect(result.current.messages).toHaveLength(4);
});

it("сетевой сбой старой страницы сохраняет историю и разрешает повтор того же курсора", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older"))
    .mockRejectedValueOnce(new ApiNetworkError(new TypeError()))
    .mockResolvedValueOnce(page([user(1), answer(2)]));

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(result.current.messages).toHaveLength(2);
  expect(result.current.olderError).toContain("Не удалось связаться");

  await act(async () => result.current.loadOlder());

  expect(result.current.messages.map((message) => message.seq)).toEqual([
    1, 2, 5, 6,
  ]);
  expect(result.current.olderError).toBeNull();
  expect(vi.mocked(messagesApi.listMessages).mock.calls[2][2]?.cursor).toBe(
    "older",
  );
});

it("invalid_cursor перечитывает последнюю страницу один раз", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "old"))
    .mockRejectedValueOnce(
      new ApiRequestError(400, "invalid_cursor", "Курсор недействителен.", {
        code: "invalid_cursor",
      }),
    )
    .mockResolvedValueOnce(page([user(7), answer(8)]));

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(messagesApi.listMessages).toHaveBeenCalledTimes(3);
  expect(vi.mocked(messagesApi.listMessages).mock.calls[2][2]).toEqual({
    limit: 30,
  });
  expect(result.current.messages.map((message) => message.seq)).toEqual([7, 8]);
});

it("ошибка после сброса курсора показывается без цикла повторов", async () => {
  const invalid = new ApiRequestError(
    400,
    "invalid_cursor",
    "Курсор недействителен.",
    { code: "invalid_cursor" },
  );

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "old"))
    .mockRejectedValueOnce(invalid)
    .mockRejectedValueOnce(invalid);

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(messagesApi.listMessages).toHaveBeenCalledTimes(3);
  expect(result.current.messages).toEqual([]);
  expect(result.current.error).toBe("Курсор недействителен.");
});

it("redact сразу скрывает текст и источники, сохраняя вопрос", async () => {
  const { result } = mount();
  await loaded(result);

  act(() => result.current.redact("answer-6"));
  hidden(result);

  expect(result.current.messages[0]).toEqual(user());

  act(() => result.current.redact("user-5"));
  expect(result.current.messages[0]).toEqual(user());
});

it("поздняя старая страница и reload не восстанавливают скрытый ответ", async () => {
  const old = deferred<MessagePage>();

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older"))
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page());

  const { result } = mount();
  await loaded(result);

  let pending!: Promise<void>;

  act(() => {
    pending = result.current.loadOlder();
    result.current.redact("answer-6");
  });

  hidden(result);

  await act(async () => {
    old.resolve(page([user(1), answer(2), answer()]));
    await pending;
  });

  hidden(result);

  act(() => result.current.reload());
  await loaded(result);
  hidden(result);
});

it("серверный redacted имеет приоритет над прежним и последующим текстом", async () => {
  const redacted: AssistantMessage = {
    ...answer(),
    redacted: true,
    content: "",
    sources: [],
  };

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older"))
    .mockResolvedValueOnce(page([redacted]))
    .mockResolvedValueOnce(page());

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());
  hidden(result);

  act(() => result.current.reload());
  await loaded(result);
  hidden(result);
});

it("смена размера страницы не сбрасывает скрытие в том же чате", async () => {
  const { result, rerender, initialProps } = mount();
  await loaded(result);

  act(() => result.current.redact("answer-6"));
  rerender({ ...initialProps, limit: 10 });

  await loaded(result);
  hidden(result);

  expect(vi.mocked(messagesApi.listMessages).mock.calls[1][2]).toEqual({
    limit: 10,
  });
});

it("скрытие действует и для ещё не загруженного ответа", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user()], "older"))
    .mockResolvedValueOnce(page([answer()]));

  const { result } = mount();
  await loaded(result);

  act(() => result.current.redact("answer-6"));
  await act(async () => result.current.loadOlder());
  hidden(result);
});

it.each([
  { items: [{ ...answer(), seq: 5 }] },
  { items: [{ ...answer(), seq: 8 }] },
  { items: [{ ...user(1), id: "answer-6" }] },
  { items: [{ ...answer(8), seq: 5 }] },
])(
  "противоречивые ID и seq очищают непроверенную историю",
  async ({ items }) => {
    vi.mocked(messagesApi.listMessages)
      .mockResolvedValueOnce(page([user(), answer()], "older"))
      .mockResolvedValueOnce(page(items as Message[]));

    const { result } = mount();
    await loaded(result);
    await act(async () => result.current.loadOlder());

    expect(result.current.messages).toEqual([]);
    expect(result.current.error).toContain("некорректный ответ");
  },
);

it("ошибка структуры следующей страницы убирает прежний текст", async () => {
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([user(), answer()], "older"))
    .mockRejectedValueOnce(new ApiResponseError(200));

  const { result } = mount();
  await loaded(result);
  await act(async () => result.current.loadOlder());

  expect(result.current.messages).toEqual([]);
  expect(result.current.hasOlder).toBe(false);
  expect(result.current.error).toBeTruthy();
});

it.each([401, 403, 404])(
  "HTTP %s убирает историю при потере доступа",
  async (status) => {
    vi.mocked(messagesApi.listMessages)
      .mockResolvedValueOnce(page([user(), answer()], "older"))
      .mockRejectedValueOnce(
        new ApiRequestError(status, "Недоступно", "Чат недоступен."),
      );

    const { result } = mount();
    await loaded(result);
    await act(async () => result.current.loadOlder());

    expect(result.current.messages).toEqual([]);
    expect(result.current.error).toBe("Чат недоступен.");
  },
);

it("ошибка первой страницы разрешает явный повтор без параллельных reload", async () => {
  vi.mocked(messagesApi.listMessages).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  const { result } = mount();
  await loaded(result);

  expect(result.current.error).toBeTruthy();

  act(() => {
    result.current.reload();
    result.current.reload();
  });

  await loaded(result);

  expect(result.current.messages).toHaveLength(2);
  expect(messagesApi.listMessages).toHaveBeenCalledTimes(2);
});

it.each(["chat", "workspace", "session"])(
  "смена %s отменяет запрос и игнорирует ответ прежнего контекста",
  async (change) => {
    const old = deferred<MessagePage>();
    const fresh = deferred<MessagePage>();

    vi.mocked(messagesApi.listMessages)
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(fresh.promise);

    const { result, rerender, initialProps } = mount();
    const signal = vi.mocked(messagesApi.listMessages).mock.calls[0][3];

    rerender({
      ...initialProps,
      ...(change === "chat"
        ? { chatId: "other-chat" }
        : change === "workspace"
          ? { workspaceId: "other-workspace" }
          : { signal: new AbortController().signal }),
    });

    expect(result.current.messages).toEqual([]);
    expect(result.current.isLoading).toBe(true);
    expect(signal?.aborted).toBe(true);

    await act(async () => old.resolve(page()));
    expect(result.current.messages).toEqual([]);

    await act(async () => fresh.resolve(page([])));
    expect(result.current.messages).toEqual([]);
  },
);

it("скрытие и содержимое не переносятся в другую сессию", async () => {
  const { result, rerender, initialProps } = mount();
  await loaded(result);

  act(() => result.current.redact("answer-6"));
  hidden(result);

  rerender({ ...initialProps, signal: new AbortController().signal });
  await loaded(result);

  expect(result.current.messages[1]).toEqual(answer());
});

it("отмена сессии очищает историю, отменяет запрос и запрещает поздний ответ", async () => {
  const old = deferred<MessagePage>();
  vi.mocked(messagesApi.listMessages).mockReturnValueOnce(old.promise);

  const { result, session } = mount();
  const signal = vi.mocked(messagesApi.listMessages).mock.calls[0][3];

  act(() => session.abort());

  expect(signal?.aborted).toBe(true);
  expect(result.current.messages).toEqual([]);

  await act(async () => old.resolve(page()));

  act(() => {
    result.current.reload();
    result.current.redact("answer-6");
  });

  await act(async () => result.current.loadOlder());

  expect(result.current.messages).toEqual([]);
  expect(messagesApi.listMessages).toHaveBeenCalledTimes(1);
});

it.each([
  [null, chatId],
  [workspaceId, null],
])("не делает запросов без пространства или чата", async (workspace, chat) => {
  const signal = new AbortController().signal;
  const { result } = renderHook(() => useChatMessages(workspace, chat, signal));

  expect(result.current.isLoading).toBe(false);

  act(() => result.current.reload());
  await act(async () => result.current.loadOlder());

  expect(messagesApi.listMessages).not.toHaveBeenCalled();
});

it("размонтирование отменяет запрос и отключает старые обработчики", async () => {
  const old = deferred<MessagePage>();
  vi.mocked(messagesApi.listMessages).mockReturnValueOnce(old.promise);

  const { result, unmount } = mount();
  const reload = result.current.reload;
  const signal = vi.mocked(messagesApi.listMessages).mock.calls[0][3];

  unmount();

  expect(signal?.aborted).toBe(true);

  await act(async () => old.resolve(page()));
  act(() => reload());

  expect(messagesApi.listMessages).toHaveBeenCalledTimes(1);
});

it("StrictMode не принимает старую историю после отмены первого запуска", async () => {
  const old = deferred<MessagePage>();

  vi.mocked(messagesApi.listMessages)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(page([]));

  const signal = new AbortController().signal;
  const { result } = renderHook(
    () => useChatMessages(workspaceId, chatId, signal),
    { wrapper: StrictMode },
  );

  await loaded(result);

  expect(vi.mocked(messagesApi.listMessages).mock.calls[0][3]?.aborted).toBe(
    true,
  );

  await act(async () => old.resolve(page()));

  expect(result.current.messages).toEqual([]);
});

it("обработчик 410, полученный до reload, скрывает ответ после нового GET", async () => {
  const { result } = mount();
  await loaded(result);

  const redact = result.current.redact;

  act(() => result.current.reload());
  await loaded(result);

  act(() => redact("answer-6"));
  hidden(result);
});

it("410 между reload и новым запросом не теряет скрытие", async () => {
  const { result } = mount();
  await loaded(result);

  act(() => {
    result.current.reload();
    result.current.redact("answer-6");
  });

  await loaded(result);
  hidden(result);
});

it("смена размера страницы сохраняет действие уже открытого источника", async () => {
  const { result, rerender, initialProps } = mount();
  await loaded(result);

  const redact = result.current.redact;

  rerender({ ...initialProps, limit: 10 });
  await loaded(result);

  act(() => redact("answer-6"));
  hidden(result);
});

it("принимает серверную пару без дублей и сохраняет порядок seq", async () => {
  const { result } = mount();
  await loaded(result);
  act(() => {
    result.current.receive([user(7), answer(8)]);
    result.current.receive([user(7), answer(8)]);
  });
  expect(result.current.messages.map((message) => message.seq)).toEqual([
    5, 6, 7, 8,
  ]);
});
it("GET, начатый до POST, не заменяет completed на pending", async () => {
  const pending = deferred<MessagePage>();
  vi.mocked(messagesApi.listMessages).mockReturnValueOnce(pending.promise);
  const { result } = mount();
  act(() => {
    result.current.receive([user(), answer()]);
  });
  expect(result.current.isLoading).toBe(false);
  await act(async () =>
    pending.resolve(
      page([
        user(),
        {
          ...answer(),
          generation_status: "pending",
          status: null,
          content: "",
          sources: [],
        },
      ]),
    ),
  );
  expect(result.current.messages[1]).toEqual(answer());
});
it("redacted из GET имеет приоритет над уже полученным POST", async () => {
  const pending = deferred<MessagePage>();
  vi.mocked(messagesApi.listMessages).mockReturnValueOnce(pending.promise);
  const { result } = mount();
  act(() => {
    result.current.receive([user(), answer()]);
  });
  await act(async () =>
    pending.resolve(
      page([user(), { ...answer(), redacted: true, content: "", sources: [] }]),
    ),
  );
  hidden(result);
});
it("пара, полученная между reload и новым GET, не теряется", async () => {
  const pending = deferred<MessagePage>();
  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page())
    .mockReturnValueOnce(pending.promise);
  const { result } = mount();
  await loaded(result);
  act(() => {
    result.current.reload();
    result.current.receive([user(7), answer(8)]);
  });
  expect(result.current.messages.map((message) => message.seq)).toEqual([7, 8]);
  await act(async () => pending.resolve(page([user(7), answer(8)])));
  expect(result.current.messages).toHaveLength(2);
});
it("410 до POST не позволяет вернуть скрытые текст и источники", async () => {
  const { result } = mount();
  await loaded(result);
  act(() => {
    result.current.redact("answer-6");
    result.current.receive([user(), answer()]);
  });
  hidden(result);
});
it("после потери доступа поздняя пара не восстанавливает историю", async () => {
  vi.mocked(messagesApi.listMessages).mockRejectedValueOnce(
    new ApiRequestError(403, "Нет доступа"),
  );
  const { result } = mount();
  await loaded(result);
  act(() => {
    expect(result.current.receive([user(), answer()])).toBe(false);
  });
  expect(result.current.messages).toEqual([]);
});
it("ошибка GET после POST сохраняет полученную пару", async () => {
  let reject!: (error: unknown) => void;
  vi.mocked(messagesApi.listMessages).mockReturnValueOnce(
    new Promise((_resolve, fail) => {
      reject = fail;
    }),
  );
  const { result } = mount();
  act(() => {
    result.current.receive([user(), answer()]);
  });
  await act(async () => reject(new ApiNetworkError(new TypeError())));
  expect(result.current.messages).toEqual([user(), answer()]);
  expect(result.current.error).toBeNull();
  expect(result.current.olderError).toBeTruthy();
});
it("поздний обработчик при смене чата не добавляет прежнюю пару", async () => {
  const { result, rerender, initialProps } = mount();
  await loaded(result);
  const receive = result.current.receive;
  rerender({ ...initialProps, chatId: "other" });
  act(() => {
    expect(receive([user(7), answer(8)])).toBe(false);
  });
});

it.each(["pending", "failed"] as const)(
  "догружает вопрос для %s с другой страницы истории без POST",
  async (generation_status) => {
    const pending = {
      ...answer(),
      generation_status,
      status: null,
      content: "",
      sources: [],
      error:
        generation_status === "failed"
          ? { code: "llm_timeout" as const, message: "Таймаут" }
          : null,
    };
    vi.mocked(messagesApi.listMessages)
      .mockResolvedValueOnce(page([pending], "question-page"))
      .mockResolvedValueOnce(page([user()]));
    const { result } = mount();
    await waitFor(() => expect(result.current.messages).toHaveLength(2));
    expect(result.current.messages.map((item) => item.id)).toEqual([
      user().id,
      pending.id,
    ]);
    expect(result.current.isRecovering).toBe(false);
    expect(messagesApi.listMessages).toHaveBeenNthCalledWith(
      2,
      workspaceId,
      chatId,
      { limit: 30, cursor: "question-page" },
      expect.any(AbortSignal),
    );
  },
);

it("не зацикливает восстановление при повторённом курсоре", async () => {
  const pending = {
    ...answer(),
    generation_status: "pending" as const,
    status: null,
    content: "",
    sources: [],
    error: null,
  };
  vi.mocked(messagesApi.listMessages).mockResolvedValue(
    page([pending], "same-cursor"),
  );
  const { result } = mount();
  await waitFor(() => expect(result.current.error).not.toBeNull());
  expect(messagesApi.listMessages).toHaveBeenCalledTimes(3);
});
