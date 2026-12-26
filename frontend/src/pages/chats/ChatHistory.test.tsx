import { getPreview } from "../../api/preview";
vi.mock("../../api/preview", () => ({
  getPreview: vi.fn(),
  listPreviewBlocks: vi.fn(),
}));
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import exchange from "../../../../qa/contracts/fixtures/message_exchange.json";
import { messagesApi } from "../../api/messages";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import type {
  AssistantMessage,
  MessagePage,
  SourceDetail,
  UserMessage,
} from "../../types/api-v1";
import { ChatHistory } from "./ChatHistory";

vi.mock("../../api/messages", () => ({
  messagesApi: { listMessages: vi.fn(), getSource: vi.fn() },
}));

const question = exchange.user_message as UserMessage;
const answer = exchange.assistant_message as AssistantMessage;
const source = answer.sources[0];

const detail: SourceDetail = {
  ...source,
  quote: "Точная серверная цитата",
  location_label: "символы 7–30",
  context: { before: "До цитаты", after: "После цитаты" },
};

function page(
  items: MessagePage["items"] = [question, answer],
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
  const props = {
    workspaceId: exchange.chat.workspace_id,
    chatId: exchange.chat.id,
    sessionSignal: session.signal,
  };

  return { ...render(<ChatHistory {...props} />), session, props };
}

async function loaded() {
  await screen.findByText(answer.content);
}

async function openSource() {
  await userEvent.click(screen.getByRole("button", { name: /^Источник 1:/ }));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(messagesApi.listMessages).mockResolvedValue(page());
  vi.mocked(messagesApi.getSource).mockResolvedValue(detail);
});

afterEach(cleanup);

it("показывает сохранённый вопрос и ответ как обычный текст", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValue(
    page([
      { ...question, content: '<img src="https://example.test/a">' },
      { ...answer, content: "<script>alert(1)</script> https://example.test" },
    ]),
  );

  const { container } = mount();

  expect(
    await screen.findByText('<img src="https://example.test/a">'),
  ).toBeInTheDocument();
  expect(
    screen.getByText("<script>alert(1)</script> https://example.test"),
  ).toBeInTheDocument();
  expect(container.querySelector("img,script,a")).toBeNull();
});

it("для пустого чата показывает пустое состояние", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValue(page([]));
  mount();

  expect(
    await screen.findByText("В этом чате пока нет сообщений."),
  ).toBeInTheDocument();
});

it("сбой истории позволяет повторить загрузку", async () => {
  vi.mocked(messagesApi.listMessages).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount();
  await screen.findByRole("alert");
  await userEvent.click(
    screen.getByRole("button", { name: "Повторить", exact: true }),
  );
  await loaded();
});

it.each(["pending", "failed"] as const)(
  "%s не показывает текст и источники генерации",
  async (generation_status) => {
    vi.mocked(messagesApi.listMessages).mockResolvedValue(
      page([
        question,
        {
          ...answer,
          generation_status,
          status: null,
          content: "Скрытый текст LLM",
          sources: answer.sources,
          error:
            generation_status === "failed"
              ? { code: "context_changed", message: "Контекст изменился" }
              : null,
        },
      ]),
    );

    mount();

    await screen.findByText(
      generation_status === "pending"
        ? "Готовим ответ…"
        : "Документы изменились во время подготовки ответа. Ответ не сохранён.",
    );

    expect(screen.queryByText("Скрытый текст LLM")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Источник/ }),
    ).not.toBeInTheDocument();
  },
);

it("redacted имеет приоритет и сохраняет вопрос", async () => {
  vi.mocked(messagesApi.listMessages).mockResolvedValue(
    page([question, { ...answer, redacted: true }]),
  );

  mount();
  await screen.findByText("Ответ недоступен: использованный документ удалён");

  expect(screen.getByText(question.content)).toBeInTheDocument();
  expect(screen.queryByText(answer.content)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^Источник/ }),
  ).not.toBeInTheDocument();
});

it.each(["partial", "insufficient_info"] as const)(
  "корректно отображает completed / %s",
  async (status) => {
    vi.mocked(messagesApi.listMessages).mockResolvedValue(
      page([question, { ...answer, status }]),
    );

    mount();
    await loaded();

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    if (status === "partial")
      expect(
        screen.getByText("Ответ содержит неполную информацию."),
      ).toBeInTheDocument();
  },
);

it("каждое открытие источника читает серверные цитату, позицию и контекст", async () => {
  mount();
  await loaded();
  await openSource();
  await screen.findByText("До цитаты");

  expect(screen.getAllByText(detail.quote)).toHaveLength(2);
  expect(screen.getByText("символы 7–30")).toBeInTheDocument();
  expect(messagesApi.getSource).toHaveBeenCalledWith(
    exchange.chat.workspace_id,
    exchange.chat.id,
    answer.id,
    source.id,
    expect.any(AbortSignal),
  );

  await userEvent.click(
    screen.getByRole("button", { name: "Закрыть источник" }),
  );

  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Источник 1:/ })).toHaveFocus();

  await openSource();
  await screen.findByText("До цитаты");

  expect(messagesApi.getSource).toHaveBeenCalledTimes(2);
});

it("Escape закрывает карточку и отменяет запрос; поздний ответ игнорируется", async () => {
  const pending = deferred<SourceDetail>();
  vi.mocked(messagesApi.getSource).mockReturnValueOnce(pending.promise);

  mount();
  await loaded();
  await openSource();

  const signal = vi.mocked(messagesApi.getSource).mock.calls[0][4];

  await userEvent.keyboard("{Escape}");
  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(detail));
  expect(screen.queryByText("До цитаты")).not.toBeInTheDocument();
});

it("ошибка источника позволяет повторить запрос без сохранённого контекста", async () => {
  vi.mocked(messagesApi.getSource).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount();
  await loaded();
  await openSource();
  await screen.findByRole("alert");

  expect(screen.queryByText(detail.quote)).not.toBeInTheDocument();

  await userEvent.click(
    screen.getByRole("button", { name: "Повторить", exact: true }),
  );
  await screen.findByText("До цитаты");
});

it("410 закрывает карточку и скрывает весь ответ, даже если следующий GET вернул старый текст", async () => {
  vi.mocked(messagesApi.getSource).mockRejectedValueOnce(
    new ApiRequestError(410, "source_unavailable", "Недоступно", {
      code: "source_unavailable",
    }),
  );

  mount();
  await loaded();
  await openSource();

  await waitFor(() =>
    expect(messagesApi.listMessages).toHaveBeenCalledTimes(2),
  );
  await waitFor(() =>
    expect(screen.queryByText("Загружаем историю…")).not.toBeInTheDocument(),
  );

  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  expect(screen.queryByText(answer.content)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^Источник/ }),
  ).not.toBeInTheDocument();
  expect(screen.getByText(question.content)).toBeInTheDocument();
});

it("возврат в приложение очищает карточку и перечитывает историю", async () => {
  mount();
  await loaded();
  await openSource();
  await screen.findByText("До цитаты");

  fireEvent.focus(window);

  await waitFor(() =>
    expect(messagesApi.listMessages).toHaveBeenCalledTimes(2),
  );
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  expect(screen.queryByText("До цитаты")).not.toBeInTheDocument();
});

it("смена чата отменяет источник и не показывает прежний ответ", async () => {
  const pending = deferred<SourceDetail>();
  vi.mocked(messagesApi.getSource).mockReturnValueOnce(pending.promise);

  const { rerender, props } = mount();
  await loaded();
  await openSource();

  const signal = vi.mocked(messagesApi.getSource).mock.calls[0][4];

  vi.mocked(messagesApi.listMessages).mockResolvedValue(page([]));
  rerender(<ChatHistory {...props} chatId="other-chat" />);

  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve(detail));

  expect(screen.queryByText(answer.content)).not.toBeInTheDocument();
  expect(screen.queryByText("До цитаты")).not.toBeInTheDocument();
});

it("отмена сессии очищает сообщения и карточку", async () => {
  const { session } = mount();
  await loaded();
  await openSource();
  await screen.findByText("До цитаты");

  act(() => session.abort());

  expect(screen.queryByText(question.content)).not.toBeInTheDocument();
  expect(screen.queryByText(answer.content)).not.toBeInTheDocument();
  expect(screen.queryByText("До цитаты")).not.toBeInTheDocument();
});

it("подгрузка старых сообщений сохраняет положение прежнего видимого сообщения", async () => {
  const pending = deferred<MessagePage>();

  vi.mocked(messagesApi.listMessages)
    .mockResolvedValueOnce(page([question, answer], "older"))
    .mockReturnValueOnce(pending.promise);

  mount();
  await loaded();

  const container = screen.getByLabelText("Сообщения");
  const first = screen.getByLabelText("Ваш вопрос");
  let offset = 100;

  first.getBoundingClientRect = () =>
    ({ top: offset, bottom: offset + 20 }) as DOMRect;

  await userEvent.click(
    screen.getByRole("button", { name: "Более старые сообщения" }),
  );

  offset = 300;

  await act(async () =>
    pending.resolve(
      page([
        { ...question, id: "old-question", seq: question.seq - 2 },
        { ...answer, id: "old-answer", seq: answer.seq - 2 },
      ]),
    ),
  );

  expect(container.scrollTop).toBe(200);
});
it("новые сообщения прокручиваются вниз только если пользователь оставался внизу", () => {
  const props = {
    workspaceId: exchange.chat.workspace_id,
    chatId: exchange.chat.id,
    sessionSignal: new AbortController().signal,
  };
  const control = {
    messages: [question, answer],
    nextCursor: null,
    hasOlder: false,
    isLoading: true,
    isLoadingOlder: false,
    error: null,
    olderError: null,
    loadOlder: vi.fn(),
    reload: vi.fn(),
    redact: vi.fn(),
    receive: vi.fn(),
  };
  const { rerender } = render(<ChatHistory {...props} history={control} />);
  const thread = screen.getByLabelText("Сообщения");
  let height = 500;
  Object.defineProperty(thread, "scrollHeight", {
    configurable: true,
    get: () => height,
  });
  Object.defineProperty(thread, "clientHeight", {
    configurable: true,
    value: 200,
  });
  rerender(
    <ChatHistory {...props} history={{ ...control, isLoading: false }} />,
  );
  thread.scrollTop = 300;
  fireEvent.scroll(thread);
  height = 700;
  const next = [...control.messages, { ...question, id: "next-user", seq: 3 }];
  rerender(
    <ChatHistory
      {...props}
      history={{ ...control, messages: next, isLoading: false }}
    />,
  );
  expect(thread.scrollTop).toBe(700);
  thread.scrollTop = 0;
  fireEvent.scroll(thread);
  height = 900;
  rerender(
    <ChatHistory
      {...props}
      history={{
        ...control,
        messages: [...next, { ...answer, id: "next-answer", seq: 4 }],
        isLoading: false,
      }}
    />,
  );
  expect(thread.scrollTop).toBe(0);
  expect(messagesApi.listMessages).not.toHaveBeenCalled();
});

it("показывает цитату один раз при пустом контексте и открывает исходную версию", async () => {
  vi.mocked(messagesApi.getSource).mockResolvedValue({
    ...detail,
    availability: "reprocessed",
    context: { before: "", after: "  " },
  });
  vi.mocked(getPreview).mockReturnValueOnce(new Promise(() => {}));
  const { session } = mount();
  await loaded();
  await openSource();
  await screen.findByText(detail.quote);
  expect(screen.queryByText("Контекст")).toBeNull();
  await userEvent.click(
    screen.getByRole("button", { name: "Открыть в документе" }),
  );
  expect(getPreview).toHaveBeenCalledWith(
    exchange.chat.workspace_id,
    detail.document_id,
    detail.run_id,
    expect.any(AbortSignal),
  );
  const dialog = screen.getByRole("dialog");
  fireEvent.keyDown(dialog, { key: "Escape" });
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText(detail.quote)).toBeVisible();
  act(() => session.abort());
  expect(screen.queryByText(detail.quote)).toBeNull();
});

it("после потери доступа в просмотре удаляет цитату и закрывает источник", async () => {
  vi.mocked(getPreview).mockRejectedValueOnce(
    new ApiRequestError(410, "source_unavailable"),
  );
  mount();
  await loaded();
  await openSource();
  await userEvent.click(
    await screen.findByRole("button", { name: "Открыть в документе" }),
  );
  await waitFor(() =>
    expect(messagesApi.listMessages).toHaveBeenCalledTimes(2),
  );
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText(detail.quote)).toBeNull();
  expect(screen.queryByRole("complementary")).toBeNull();
});
