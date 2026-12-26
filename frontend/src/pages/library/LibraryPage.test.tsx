import { getPreview } from "../../api/preview";
vi.mock("../../api/preview", () => ({
  getPreview: vi.fn(),
  listPreviewBlocks: vi.fn(),
}));
vi.mock("../../api/folders", () => ({ foldersApi: { list: vi.fn() } }));
import { foldersApi } from "../../api/folders";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import authFixture from "../../../../qa/contracts/fixtures/auth_response.json";
import workspaceFixture from "../../../../qa/contracts/fixtures/workspace.json";
import documentFixture from "../../../../qa/contracts/fixtures/document.json";
import { authApi } from "../../api/auth";
import { workspacesApi } from "../../api/workspaces";
import { documentsApi } from "../../api/documents";
import { ApiNetworkError, ApiRequestError } from "../../api/errors";
import { notifySessionExpired } from "../../api/session-events";
import { AuthProvider } from "../../auth/AuthProvider";
import { saveFile } from "../../utils/save-file";
import type { Document, DocumentPage } from "../../types/api-v1";
import { LibraryPage } from "./LibraryPage";

vi.mock("../../api/auth", () => ({
  authApi: { getMe: vi.fn(), logout: vi.fn() },
}));

vi.mock("../../api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn(),
    getWorkspace: vi.fn(),
  },
}));

vi.mock("../../api/documents", () => ({
  documentsApi: {
    listDocuments: vi.fn(),
    getDocument: vi.fn(),
    uploadDocument: vi.fn(),
    deleteDocument: vi.fn(),
    getOriginal: vi.fn(),
  },
}));

vi.mock("../../utils/save-file", () => ({ saveFile: vi.fn() }));

const document = documentFixture as Document;

const page = (
  items: Document[] = [document],
  next_cursor: string | null = null,
): DocumentPage => ({
  items,
  total: items.length,
  next_cursor,
});

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(foldersApi.list).mockResolvedValue({ items: [] });

  vi.mocked(authApi.getMe).mockResolvedValue(authFixture);
  vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue({
    items: [workspaceFixture],
  });
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue(workspaceFixture);
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page());
  vi.mocked(documentsApi.getDocument).mockResolvedValue({
    ...document,
    status: "ready",
    version: 3,
  });
});

afterEach(cleanup);

function mount() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <LibraryPage />
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function loaded() {
  return screen.findByRole("button", { name: document.filename });
}

it("показывает библиотеку, серверные квоты и переход к папкам", async () => {
  mount();
  await loaded();

  expect(screen.queryByText("Корень")).not.toBeInTheDocument();
  const info = screen.getByLabelText("Информация о загрузке и хранилище");
  const limits = info.closest("details");
  expect(screen.getByText(/Занято /)).not.toBeVisible();
  expect(limits).not.toHaveAttribute("open");
  await userEvent.click(info);
  expect(screen.getByText(/Занято /)).toBeVisible();
  expect(limits).toHaveAttribute("open");
  expect(screen.getByText(/Документы: 1 из 200/)).toBeVisible();
  expect(
    within(screen.getByRole("table")).getByText("Готов"),
  ).toBeInTheDocument();

  expect(screen.getByRole("button", { name: "Папки" })).toBeEnabled();
  expect(
    screen.queryByRole("button", {
      name: /переобработ|настройки/i,
    }),
  ).not.toBeInTheDocument();

  expect(documentsApi.listDocuments).toHaveBeenCalledWith(
    workspaceFixture.id,
    expect.objectContaining({ sort: "created_at", order: "desc" }),
    expect.any(AbortSignal),
  );
});

it("отличает пустую библиотеку от отсутствия результатов поиска", async () => {
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page([]));

  mount();
  await screen.findByText("Здесь будут ваши документы");

  await userEvent.type(screen.getByLabelText("Название"), "нет совпадений");
  await userEvent.click(screen.getByRole("button", { name: "Применить" }));

  await screen.findByText("Документы не найдены");

  expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
    workspaceFixture.id,
    expect.objectContaining({ q: "нет совпадений" }),
    expect.any(AbortSignal),
  );
});

it("передаёт серверу фильтры, включённый конечный день и сортировку; сброс убирает фильтры", async () => {
  mount();
  await loaded();

  await userEvent.type(screen.getByLabelText("Название"), "  договор  ");
  await userEvent.selectOptions(screen.getByLabelText("Статус"), "ready");

  fireEvent.change(screen.getByLabelText("Загружено с"), {
    target: { value: "2026-12-01" },
  });
  fireEvent.change(screen.getByLabelText("Загружено по"), {
    target: { value: "2026-12-02" },
  });

  await userEvent.selectOptions(
    screen.getByLabelText("Сортировка"),
    "filename",
  );
  await userEvent.selectOptions(screen.getByLabelText("Порядок"), "asc");
  await userEvent.click(screen.getByRole("button", { name: "Применить" }));

  await waitFor(() =>
    expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
      workspaceFixture.id,
      expect.objectContaining({
        q: "договор",
        status: "ready",
        sort: "filename",
        order: "asc",
        created_from: new Date("2026-12-01T00:00:00").toISOString(),
        created_to: new Date("2026-12-03T00:00:00").toISOString(),
      }),
      expect.any(AbortSignal),
    ),
  );

  await userEvent.click(screen.getByRole("button", { name: "Сбросить" }));

  await waitFor(() =>
    expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
      workspaceFixture.id,
      expect.objectContaining({
        q: undefined,
        status: undefined,
        created_from: undefined,
        created_to: undefined,
        sort: "created_at",
        order: "desc",
      }),
      expect.any(AbortSignal),
    ),
  );
});

it("не отправляет некорректный диапазон дат", async () => {
  mount();
  await loaded();

  fireEvent.change(screen.getByLabelText("Загружено с"), {
    target: { value: "2026-12-05" },
  });
  fireEvent.change(screen.getByLabelText("Загружено по"), {
    target: { value: "2026-12-02" },
  });

  await userEvent.click(screen.getByRole("button", { name: "Применить" }));

  expect(screen.getByRole("alert")).toHaveTextContent("Начало периода");
  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(1);
});

it("пагинация добавляет документы без дублей и сохраняет непрозрачный курсор", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([document], "opaque+cursor="))
    .mockResolvedValueOnce(
      page([document, { ...document, id: "second", filename: "second.txt" }]),
    );

  mount();
  await loaded();

  await userEvent.click(screen.getByRole("button", { name: "Показать ещё" }));
  await screen.findByRole("button", { name: "second.txt" });

  expect(
    screen.getAllByRole("button", { name: document.filename }),
  ).toHaveLength(1);

  expect(documentsApi.listDocuments).toHaveBeenLastCalledWith(
    workspaceFixture.id,
    expect.objectContaining({ cursor: "opaque+cursor=" }),
    expect.any(AbortSignal),
  );
});

it("удаляет только после подтверждения, затем обновляет список и квоты", async () => {
  vi.mocked(documentsApi.deleteDocument).mockResolvedValue();

  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: `Удалить ${document.filename}` }),
  );

  const dialog = screen.getByRole("dialog", {
    name: "Удалить документ?",
  });

  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();

  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page([]));

  await userEvent.click(
    within(dialog).getByRole("button", { name: "Удалить", exact: true }),
  );

  await screen.findByText("Здесь будут ваши документы");

  expect(documentsApi.deleteDocument).toHaveBeenCalledWith(
    workspaceFixture.id,
    document.id,
    expect.any(AbortSignal),
  );
  expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("отмена удаления не делает DELETE; ошибка сервера сохраняет документ и диалог", async () => {
  vi.mocked(documentsApi.deleteDocument).mockRejectedValue(
    new ApiRequestError(500, "internal_error", "Не удалось удалить файл."),
  );

  mount();
  await loaded();

  const button = screen.getByRole("button", {
    name: `Удалить ${document.filename}`,
  });

  await userEvent.click(button);
  await userEvent.click(screen.getByRole("button", { name: "Отмена" }));

  expect(documentsApi.deleteDocument).not.toHaveBeenCalled();

  await userEvent.click(button);

  const dialog = screen.getByRole("dialog");

  await userEvent.click(
    within(dialog).getByRole("button", { name: "Удалить", exact: true }),
  );

  await waitFor(() =>
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "Не удалось удалить",
    ),
  );

  expect(
    screen.getByRole("button", { name: document.filename }),
  ).toBeInTheDocument();
});

it("скрывает удаление при can_delete=false и блокирует запись в архиве", async () => {
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(
    page([{ ...document, can_delete: false }]),
  );
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...workspaceFixture,
    status: "archived",
  });

  mount();
  await loaded();

  expect(
    screen.queryByRole("button", {
      name: `Удалить ${document.filename}`,
    }),
  ).not.toBeInTheDocument();

  expect(
    screen.getByRole("button", { name: "Загрузить документ" }),
  ).toBeDisabled();

  expect(screen.getByText(/Доступно только чтение/)).toBeInTheDocument();
});

it("сохраняет оригинал через безопасный обработчик скачивания", async () => {
  const blob = new Blob(["текст"], {
    type: "application/octet-stream",
  });

  vi.mocked(documentsApi.getOriginal).mockResolvedValue({
    blob,
    filename: "Договор.txt",
  });

  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: document.filename }),
  );

  await waitFor(() =>
    expect(saveFile).toHaveBeenCalledWith(
      blob,
      "Договор.txt",
      expect.any(AbortSignal),
    ),
  );
});

it("404 при скачивании убирает недоступный документ, не сохраняя файл", async () => {
  vi.mocked(documentsApi.getOriginal).mockRejectedValue(
    new ApiRequestError(404, "Документ недоступен.", undefined, {
      code: "document_not_found",
    }),
  );

  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: document.filename }),
  );

  await screen.findByText("Документ уже удалён или больше недоступен.");

  expect(
    screen.queryByRole("button", { name: document.filename }),
  ).not.toBeInTheDocument();

  expect(saveFile).not.toHaveBeenCalled();
});

it("загрузка в очереди переходит в ready через GET document", async () => {
  vi.mocked(documentsApi.listDocuments)
    .mockResolvedValueOnce(page([]))
    .mockResolvedValue(page([{ ...document, status: "uploaded" }]));

  vi.mocked(documentsApi.uploadDocument).mockResolvedValue({
    ...document,
    status: "uploaded",
  });

  mount();

  await screen.findByText("Здесь будут ваши документы");
  await userEvent.click(
    screen.getByRole("button", { name: "Загрузить документ" }),
  );

  const input = globalThis.document.querySelector(
    'input[type="file"]',
  ) as HTMLInputElement;

  fireEvent.change(input, {
    target: {
      files: [
        new File(["текст"], document.filename, {
          type: "text/plain",
        }),
      ],
    },
  });

  await userEvent.click(
    screen.getByRole("button", { name: "Загрузить", exact: true }),
  );

  await waitFor(() =>
    expect(
      within(screen.getByRole("table")).getByText("Готов"),
    ).toBeInTheDocument(),
  );

  expect(documentsApi.getDocument).toHaveBeenCalledWith(
    workspaceFixture.id,
    document.id,
    expect.any(AbortSignal),
  );
});

it("ошибка чтения библиотеки даёт повторить запрос", async () => {
  vi.mocked(documentsApi.listDocuments).mockRejectedValueOnce(
    new ApiNetworkError(new TypeError()),
  );

  mount();
  await screen.findByRole("alert");

  await userEvent.click(
    screen.getByRole("button", { name: "Повторить", exact: true }),
  );

  await loaded();

  expect(documentsApi.listDocuments).toHaveBeenCalledTimes(2);
});

it("потеря сессии скрывает приватные документы и отменяет запросы", async () => {
  mount();
  await loaded();

  const signal = vi.mocked(documentsApi.listDocuments).mock.calls[0][2];

  act(() => notifySessionExpired());

  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: document.filename }),
    ).not.toBeInTheDocument(),
  );

  expect(signal?.aborted).toBe(true);
});

it("blob_not_found оставляет документ в библиотеке и позволяет удалить его", async () => {
  vi.mocked(documentsApi.getOriginal).mockRejectedValue(
    new ApiRequestError(
      404,
      "Оригинал файла отсутствует.",
      "Оригинал файла отсутствует.",
      {
        code: "blob_not_found",
      },
    ),
  );
  vi.mocked(documentsApi.deleteDocument).mockResolvedValue();
  mount();
  await loaded();

  await userEvent.click(
    screen.getByRole("button", { name: document.filename }),
  );
  await screen.findByText("Оригинал файла отсутствует.");
  expect(screen.getByRole("button", { name: document.filename })).toBeEnabled();
  expect(
    screen.queryByText("Документ уже удалён или больше недоступен."),
  ).not.toBeInTheDocument();
  expect(saveFile).not.toHaveBeenCalled();

  await userEvent.click(
    screen.getByRole("button", { name: `Удалить ${document.filename}` }),
  );
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page([]));
  await userEvent.click(
    within(screen.getByRole("dialog", { name: "Удалить документ?" })).getByRole(
      "button",
      { name: "Удалить", exact: true },
    ),
  );
  await screen.findByText("Здесь будут ваши документы");
  expect(documentsApi.deleteDocument).toHaveBeenCalledWith(
    workspaceFixture.id,
    document.id,
    expect.any(AbortSignal),
  );
});

it("показывает активную версию отдельно от скачивания в архивном пространстве", async () => {
  vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
    ...workspaceFixture,
    status: "archived",
  });
  vi.mocked(getPreview).mockReturnValueOnce(new Promise(() => {}));
  mount();
  await loaded();
  await userEvent.click(
    screen.getByRole("button", { name: `Открыть ${document.filename}` }),
  );
  expect(getPreview).toHaveBeenCalledWith(
    workspaceFixture.id,
    document.id,
    undefined,
    expect.any(AbortSignal),
  );
  expect(documentsApi.getOriginal).not.toHaveBeenCalled();
  expect(screen.getByRole("dialog", { name: document.filename })).toBeVisible();
  await userEvent.click(
    screen.getByRole("button", { name: "Закрыть предпросмотр" }),
  );
  expect(vi.mocked(getPreview).mock.calls[0][3]?.aborted).toBe(true);
});

it("не открывает предпросмотр документа с ошибкой обработки", async () => {
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(
    page([{ ...document, status: "error" }]),
  );
  mount();
  await loaded();
  expect(
    screen.queryByRole("button", { name: `Открыть ${document.filename}` }),
  ).toBeNull();
});
