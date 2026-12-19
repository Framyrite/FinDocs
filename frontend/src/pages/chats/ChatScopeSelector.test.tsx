import { foldersApi } from "../../api/folders";
import { useState } from "react";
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
import fixture from "../../../../qa/contracts/fixtures/document.json";
import { documentsApi } from "../../api/documents";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import type { Document, DocumentPage } from "../../types/api-v1";
import { ChatScopeSelector } from "./ChatScopeSelector";
import type { ChatScope } from "./ChatScopeSelector";

vi.mock("../../api/documents", () => ({
  documentsApi: { listDocuments: vi.fn(), getDocument: vi.fn() },
}));

vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
const first = fixture as Document;
const second = { ...first, id: "second", filename: "Другой файл.txt" };
const change = vi.fn();

function page(
  items = [first, second],
  next_cursor: string | null = null,
): DocumentPage {
  return { items, total: items.length, next_cursor };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function Harness({
  initial,
  signal,
  disabled = false,
  workspaceId = first.workspace_id,
}: {
  initial: ChatScope | null;
  signal: AbortSignal;
  disabled?: boolean;
  workspaceId?: string;
}) {
  const [value, setValue] = useState(initial);

  return (
    <>
      <ChatScopeSelector
        workspaceId={workspaceId}
        sessionSignal={signal}
        value={value}
        disabled={disabled}
        onChange={(next) => {
          change(next);
          setValue(next);
        }}
      />
      <output data-testid="selection">{JSON.stringify(value)}</output>
    </>
  );
}

function mount(initial: ChatScope | null = null, disabled = false) {
  const session = new AbortController();

  return {
    ...render(
      <Harness initial={initial} signal={session.signal} disabled={disabled} />,
    ),
    session,
  };
}

async function open() {
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  await screen.findByRole("checkbox", { name: first.filename });
}

function selection() {
  return JSON.parse(screen.getByTestId("selection").textContent!);
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page());
  vi.mocked(documentsApi.getDocument).mockImplementation(
    async (_workspace, id) => ({ ...first, id }),
  );
});

afterEach(cleanup);

it("начинает с пустого выбора и не загружает список до открытия", async () => {
  mount();

  expect(selection()).toBeNull();
  expect(
    screen.getByRole("button", {
      name: "Область поиска: Документы не выбраны",
    }),
  ).toBeInTheDocument();
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();

  await open();

  expect(documentsApi.listDocuments).toHaveBeenCalledWith(
    first.workspace_id,
    expect.objectContaining({
      status: "ready",
      limit: 50,
      sort: "filename",
      order: "asc",
    }),
    expect.any(AbortSignal),
  );
});

it("«Все» — отдельный scope и не включает галочки файлов", async () => {
  mount();
  await open();

  await userEvent.click(
    screen.getByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );

  expect(selection()).toEqual({ type: "workspace" });
  expect(
    screen.getByRole("checkbox", { name: first.filename }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: second.filename }),
  ).not.toBeChecked();

  await userEvent.click(
    screen.getByRole("checkbox", { name: second.filename }),
  );

  expect(selection()).toEqual({ type: "documents", document_ids: [second.id] });
});

it("снятие последней галочки оставляет пустой выбор", async () => {
  mount();
  await open();

  await userEvent.click(screen.getByRole("checkbox", { name: first.filename }));
  await userEvent.click(screen.getByRole("checkbox", { name: first.filename }));

  expect(selection()).toBeNull();
  expect(
    screen.getByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  ).toHaveAttribute("aria-pressed", "false");
});

it("серверный поиск сохраняет выбранный файл вне результатов", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page())
    .mockResolvedValueOnce(page([second]));

  mount();
  await open();

  await userEvent.click(screen.getByRole("checkbox", { name: first.filename }));
  await userEvent.type(
    screen.getByLabelText("Поиск файлов для выбора"),
    "  Другой  ",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Найти", exact: true }),
  );

  await waitFor(() =>
    expect(
      screen.queryByRole("checkbox", { name: first.filename }),
    ).not.toBeInTheDocument(),
  );

  await userEvent.click(
    await screen.findByRole("checkbox", { name: second.filename }),
  );

  expect(selection()).toEqual({
    type: "documents",
    document_ids: [first.id, second.id],
  });
  expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
    first.workspace_id,
    expect.objectContaining({ q: "Другой" }),
    expect.any(AbortSignal),
  );
});

it("пагинация не теряет выбор первой страницы", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([first], "next"))
    .mockResolvedValueOnce(page([second]));

  mount();
  await open();

  await userEvent.click(screen.getByRole("checkbox", { name: first.filename }));
  await userEvent.click(
    screen.getByRole("button", { name: "Показать ещё файлы" }),
  );
  await screen.findByRole("checkbox", { name: second.filename });

  expect(screen.getByRole("checkbox", { name: first.filename })).toBeChecked();
  expect(selection()).toEqual({ type: "documents", document_ids: [first.id] });
});

it.each(["uploaded", "processing", "error"] as const)(
  "не позволяет выбрать %s даже при неверно отфильтрованном списке",
  async (status) => {
    vi.mocked(documentsApi.listDocuments).mockResolvedValue(
      page([first, { ...second, status }]),
    );

    mount();
    await open();

    expect(
      screen.queryByRole("checkbox", { name: second.filename }),
    ).not.toBeInTheDocument();
  },
);

it.each([403, 404])(
  "HTTP %s выбранного файла не переключает scope на workspace",
  async (status) => {
    vi.mocked(documentsApi.getDocument).mockRejectedValue(
      new ApiRequestError(status, "Недоступно"),
    );

    mount({ type: "documents", document_ids: [first.id] });
    await open();
    await screen.findByText(/Часть выбранных файлов недоступна/);
    expect(selection()).toEqual({
      type: "documents",
      document_ids: [first.id],
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Убрать недоступные файлы" }),
    );
    await waitFor(() => expect(selection()).toBeNull());

    expect(change).not.toHaveBeenCalledWith({ type: "workspace" });
  },
);

it("исключает подтверждённо недоступный ID только после явного подтверждения", async () => {
  vi.mocked(documentsApi.getDocument).mockImplementation(
    async (_workspace, id) => ({
      ...first,
      id,
      status: id === first.id ? "processing" : "ready",
    }),
  );

  mount({ type: "documents", document_ids: [first.id, second.id] });
  await open();

  await screen.findByText(/Часть выбранных файлов недоступна/);
  expect(selection()).toEqual({
    type: "documents",
    document_ids: [first.id, second.id],
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Убрать недоступные файлы" }),
  );
  await waitFor(() =>
    expect(selection()).toEqual({
      type: "documents",
      document_ids: [second.id],
    }),
  );
});

it("сетевой сбой проверки не удаляет выбор и позволяет повторить открытием", async () => {
  vi.mocked(documentsApi.getDocument).mockRejectedValue(
    new ApiNetworkError(new TypeError()),
  );

  mount({ type: "documents", document_ids: [first.id] });
  await open();
  await screen.findByRole("alert");

  expect(selection()).toEqual({ type: "documents", document_ids: [first.id] });

  vi.mocked(documentsApi.getDocument).mockResolvedValue(first);
  await userEvent.keyboard("{Escape}");
  await open();

  await waitFor(() =>
    expect(screen.queryByRole("alert")).not.toBeInTheDocument(),
  );
});

it("возврат в окно проверяет выбор и при закрытом списке", async () => {
  mount({ type: "documents", document_ids: [first.id] });

  vi.mocked(documentsApi.getDocument).mockRejectedValue(
    new ApiRequestError(404, "Нет файла"),
  );

  fireEvent.focus(window);
  await screen.findByText(/Часть выбранных файлов недоступна/);
  expect(selection()).toEqual({ type: "documents", document_ids: [first.id] });
  expect(
    screen.queryByRole("group", { name: "Документы для вопроса" }),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Убрать недоступные файлы" }),
  );
  expect(selection()).toBeNull();
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();
});

it("поздняя проверка не заменяет выбранный пользователем режим «Все»", async () => {
  const pending = deferred<Document>();
  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  mount({ type: "documents", document_ids: [first.id] });
  await open();

  await userEvent.click(
    screen.getByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );

  await act(async () => pending.resolve({ ...first, status: "error" }));

  expect(selection()).toEqual({ type: "workspace" });
});

it("при 100 выбранных файлах блокирует новые галочки, но разрешает снять выбранную", async () => {
  const ids = [
    first.id,
    ...Array.from({ length: 99 }, (_, index) => `id-${index}`),
  ];

  mount({ type: "documents", document_ids: ids });
  await open();

  expect(
    screen.getByRole("checkbox", { name: second.filename }),
  ).toBeDisabled();

  await userEvent.click(screen.getByRole("checkbox", { name: first.filename }));

  expect(screen.getByRole("checkbox", { name: second.filename })).toBeEnabled();
  expect(selection().document_ids).toHaveLength(99);
});

it("очистка выбора и Escape работают без переключения на «Все»", async () => {
  mount({ type: "workspace" });
  await open();

  await userEvent.click(screen.getByRole("button", { name: "Очистить выбор" }));
  expect(selection()).toBeNull();

  await userEvent.keyboard("{Escape}");

  expect(
    screen.queryByRole("group", { name: "Документы для вопроса" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  ).toHaveFocus();
});

it("недоступный для редактирования чат не открывает выбор", async () => {
  mount(null, true);

  expect(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  ).toBeDisabled();
  expect(documentsApi.listDocuments).not.toHaveBeenCalled();
});

it("отмена сессии прекращает проверку и игнорирует поздний результат", async () => {
  const pending = deferred<Document>();
  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { session } = mount({ type: "documents", document_ids: [first.id] });
  await open();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  act(() => session.abort());
  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve({ ...first, status: "error" }));

  expect(change).not.toHaveBeenCalled();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});

it("размонтирование отменяет проверку выбранного файла", async () => {
  const pending = deferred<Document>();
  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(pending.promise);

  const { unmount } = mount({ type: "documents", document_ids: [first.id] });
  await open();

  const signal = vi.mocked(documentsApi.getDocument).mock.calls[0][2];

  unmount();
  expect(signal?.aborted).toBe(true);

  await act(async () => pending.resolve({ ...first, status: "error" }));

  expect(change).not.toHaveBeenCalled();
});

it("предлагает готовый PDF в Beta", async () => {
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(
    page([{ ...first, format: "pdf" }]),
  );

  mount();
  await userEvent.click(
    screen.getByRole("button", { name: /^Область поиска:/ }),
  );
  expect(
    await screen.findByRole("checkbox", { name: first.filename }),
  ).toBeEnabled();
});

it("поиск длиннее 100 символов не отправляется", async () => {
  mount();
  await open();

  fireEvent.change(screen.getByLabelText("Поиск файлов для выбора"), {
    target: { value: "я".repeat(101) },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Найти", exact: true }),
  );

  expect(screen.getByRole("alert")).toHaveTextContent("до 100 символов");
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("ошибка прежней проверки не появляется после выбора «Все»", async () => {
  const pending = deferred<Document>();

  vi.mocked(documentsApi.getDocument).mockReturnValueOnce(
    pending.promise.then(() => {
      throw new ApiNetworkError(new TypeError());
    }),
  );

  mount({ type: "documents", document_ids: [first.id] });
  await open();

  await userEvent.click(
    screen.getByRole("button", {
      name: "Все документы пространства",
      exact: true,
    }),
  );

  await act(async () => pending.resolve(first));

  expect(selection()).toEqual({ type: "workspace" });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("потеря выбранной папки при возврате в окно требует нового явного выбора", async () => {
  const folder = {
    id: "f",
    name: "Курс",
    workspace_id: first.workspace_id,
    parent_id: null,
    depth: 1,
    version: 1,
    document_count: 0,
    created_at: first.created_at,
    updated_at: first.updated_at,
  };
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [folder] });
  mount();
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Выбрать папки" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: "Курс" }));
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Включить вложенные папки" }),
  );
  expect(selection()).toEqual({
    type: "folders",
    folder_ids: ["f"],
    include_subfolders: true,
  });
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });
  act(() => window.dispatchEvent(new Event("focus")));
  await screen.findByText(/Не удалось подтвердить выбранные папки/);
  expect(selection().folder_ids).toEqual(["f"]);
  await userEvent.click(
    screen.getByRole("button", { name: "Сбросить выбор папок" }),
  );
  expect(selection()).toBeNull();
});
