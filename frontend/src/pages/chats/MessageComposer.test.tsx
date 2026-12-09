import {
  cleanup,
  render,
  screen,
  waitFor,
  act,
  fireEvent,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import exchangeFixture from "../../../../qa/contracts/fixtures/message_exchange.json";
import { messagesApi } from "../../api/messages";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { useMessageSender } from "../../hooks/useMessageSender";
import type { MessageExchange } from "../../types/api-v1";
import type { ChatScope } from "./ChatScopeSelector";
import { MessageComposer } from "./MessageComposer";
vi.mock("../../api/messages", () => ({
  messagesApi: { createMessage: vi.fn() },
}));
const exchange = exchangeFixture as MessageExchange;
const received = vi.fn();
const signal = new AbortController().signal;
function Harness({
  scope = { type: "workspace" },
  disabled = false,
  generating = false,
  onScopeChange,
}: {
  scope?: ChatScope | null;
  disabled?: boolean;
  generating?: boolean;
  onScopeChange?: (scope: ChatScope) => void;
}) {
  const sender = useMessageSender({
    workspaceId: exchange.chat.workspace_id,
    chatId: exchange.chat.id,
    sessionSignal: signal,
    canSend: !disabled,
    generating,
    onExchange: received,
    onRefresh: () => {},
  });
  return (
    <MessageComposer
      sender={sender}
      scope={scope}
      disabled={disabled}
      generating={generating}
      onScopeChange={onScopeChange}
    />
  );
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(messagesApi.createMessage).mockResolvedValue(exchange);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
it("очищает ввод до завершения POST и блокирует повторную отправку", async () => {
  const pending = deferred<MessageExchange>();
  vi.mocked(messagesApi.createMessage).mockReturnValueOnce(pending.promise);
  render(<Harness />);
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  await userEvent.type(input, "Когда платить?");
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  expect(input).toHaveValue("");
  expect(input).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  ).toBeDisabled();
  expect(screen.getByRole("checkbox")).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Готовим ответ");
  await act(async () => pending.resolve(exchange));
  await waitFor(() => expect(input).toBeEnabled());
});
it("не отправляет пустой вопрос, пробелы, длинный вопрос и пустой scope", async () => {
  const { rerender } = render(<Harness />);
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  expect(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  ).toBeDisabled();
  fireEvent.change(input, { target: { value: "   " } });
  fireEvent.keyDown(input, { key: "Enter" });
  fireEvent.change(input, { target: { value: "я".repeat(2001) } });
  fireEvent.keyDown(input, { key: "Enter" });
  rerender(<Harness scope={null} />);
  fireEvent.change(input, { target: { value: "Вопрос" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
});
it("Shift+Enter добавляет строку, Enter отправляет и use_history можно выключить", async () => {
  render(<Harness />);
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Учитывать предыдущие сообщения" }),
  );
  await userEvent.type(input, "Первая{Shift>}{Enter}{/Shift}Вторая");
  expect(input).toHaveValue("Первая\nВторая");
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
  await userEvent.keyboard("{Enter}");
  await waitFor(() =>
    expect(messagesApi.createMessage).toHaveBeenCalledTimes(1),
  );
  expect(vi.mocked(messagesApi.createMessage).mock.calls[0][2]).toMatchObject({
    question: "Первая\nВторая",
    use_history: false,
  });
});
it("Enter во время IME не отправляет незавершённый текст", () => {
  render(<Harness />);
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  fireEvent.change(input, { target: { value: "Вопрос" } });
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(messagesApi.createMessage).not.toHaveBeenCalled();
});
it("повтор после сети использует тот же вопрос и UUID", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  render(<Harness />);
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Исходный вопрос",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Повторить отправку" }),
  );
  await waitFor(() => expect(received).toHaveBeenCalled());
  expect(vi.mocked(messagesApi.createMessage).mock.calls[1][2]).toEqual(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2],
  );
});
it("редактирование восстанавливает текст и отправляет изменённый вопрос с новым UUID", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiRequestError(422, "scope_invalid", "Выберите другие документы.", {
      code: "scope_invalid",
    }),
  );
  render(<Harness />);
  const input = screen.getByRole("textbox", { name: "Вопрос" });
  await userEvent.type(input, "Первый вопрос");
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Изменить вопрос" }),
  );
  expect(input).toHaveValue("Первый вопрос");
  expect(input).toHaveFocus();
  await userEvent.type(input, " дополнен");
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await waitFor(() => expect(received).toHaveBeenCalled());
  expect(
    vi.mocked(messagesApi.createMessage).mock.calls[1][2].client_message_id,
  ).not.toBe(
    vi.mocked(messagesApi.createMessage).mock.calls[0][2].client_message_id,
  );
});
it("Retry-After блокирует кнопку и не вызывает автоматический POST", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
      new ApiRequestError(409, "message_in_progress", "Подождите.", {
        code: "message_in_progress",
        retryAfterSeconds: 2,
      }),
    );
    render(<Harness />);
    const input = screen.getByRole("textbox", { name: "Вопрос" });
    fireEvent.change(input, { target: { value: "Вопрос" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Отправить вопрос" }));
    });
    expect(
      screen.getByRole("button", {
        name: "Повтор будет доступен после ожидания",
      }),
    ).toBeDisabled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(
      screen.getByRole("button", { name: "Повторить отправку" }),
    ).toBeEnabled();
    expect(messagesApi.createMessage).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});
it.each([{ disabled: true }, { generating: true }])(
  "блокирует форму при запрете записи или уже идущей генерации",
  (props) => {
    render(<Harness {...props} />);
    expect(screen.getByRole("textbox", { name: "Вопрос" })).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Отправить вопрос" }),
    ).toBeDisabled();
  },
);

it("pending блокирует редактирование, сохраняя возможность повтора прежнего запроса", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const { rerender } = render(<Harness />);
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Вопрос",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await screen.findByRole("button", { name: "Изменить вопрос" });
  rerender(<Harness generating />);
  expect(
    screen.getByRole("button", { name: "Изменить вопрос" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Повторить отправку" }),
  ).toBeEnabled();
});

it("редактирование восстанавливает исходный scope вместе с вопросом и use_history", async () => {
  vi.mocked(messagesApi.createMessage).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );
  const originalScope: ChatScope = {
    type: "documents",
    document_ids: ["original-document"],
  };
  const onScopeChange = vi.fn();
  const { rerender } = render(
    <Harness scope={originalScope} onScopeChange={onScopeChange} />,
  );
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Учитывать предыдущие сообщения" }),
  );
  await userEvent.type(
    screen.getByRole("textbox", { name: "Вопрос" }),
    "Исходный вопрос",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Отправить вопрос" }),
  );
  await screen.findByRole("button", { name: "Изменить вопрос" });
  rerender(
    <Harness scope={{ type: "workspace" }} onScopeChange={onScopeChange} />,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Изменить вопрос" }),
  );
  expect(onScopeChange).toHaveBeenCalledExactlyOnceWith(originalScope);
  expect(screen.getByRole("textbox", { name: "Вопрос" })).toHaveValue(
    "Исходный вопрос",
  );
  expect(
    screen.getByRole("checkbox", { name: "Учитывать предыдущие сообщения" }),
  ).not.toBeChecked();
});
