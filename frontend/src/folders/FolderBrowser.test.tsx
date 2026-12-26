import { useState } from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { foldersApi } from "../api/folders";
import { ApiRequestError } from "../api/errors";
import { FolderBrowser } from "./FolderBrowser";
import type { Folder } from "./folder-tree";
vi.mock("../api/folders", () => ({
  foldersApi: {
    list: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    remove: vi.fn(),
  },
}));
let folder: Folder;
const signal = new AbortController().signal;
function Harness({ canEdit = true }: { canEdit?: boolean }) {
  const [selected, setSelected] = useState<string | null>("folder");
  return (
    <FolderBrowser
      workspace="team"
      signal={signal}
      canEdit={canEdit}
      selected={selected}
      onSelect={setSelected}
    />
  );
}
beforeEach(() => {
  vi.resetAllMocks();
  folder = {
    id: "folder",
    workspace_id: "team",
    name: "Курс",
    parent_id: null,
    depth: 1,
    version: 7,
    document_count: 0,
    created_at: "2026-01-01T10:00:00Z",
    updated_at: "2026-01-01T10:00:00Z",
  };
  vi.mocked(foldersApi.list).mockImplementation(async () => ({
    items: [folder],
  }));
});
afterEach(cleanup);
it("пустая папка удаляется только после подтверждения", async () => {
  vi.mocked(foldersApi.remove).mockResolvedValue();
  render(<Harness />);
  await screen.findByRole("button", { name: "Удалить папку" });
  await userEvent.click(screen.getByRole("button", { name: "Удалить папку" }));
  expect(foldersApi.remove).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
  await waitFor(() =>
    expect(foldersApi.remove).toHaveBeenCalledWith(
      "team",
      "folder",
      expect.any(AbortSignal),
    ),
  );
});
it("viewer читает путь без кнопок изменения", async () => {
  render(<Harness canEdit={false} />);
  await screen.findByRole("button", { name: "Курс" });
  expect(
    screen.queryByRole("button", { name: "Создать папку" }),
  ).not.toBeInTheDocument();
});
it("конфликт версии перечитывает дерево и требует новое подтверждение", async () => {
  vi.mocked(foldersApi.update)
    .mockImplementationOnce(async () => {
      folder = { ...folder, version: 8 };
      throw new ApiRequestError(409, "conflict", undefined, {
        code: "version_conflict",
      });
    })
    .mockResolvedValueOnce({ ...folder, version: 9 });
  render(<Harness />);
  await screen.findByRole("button", { name: "Переименовать папку" });
  await userEvent.click(
    screen.getByRole("button", { name: "Переименовать папку" }),
  );
  await userEvent.clear(screen.getByLabelText("Название папки"));
  await userEvent.type(screen.getByLabelText("Название папки"), "Новый курс");
  await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
  await screen.findByText(/Данные изменились/);
  expect(foldersApi.update).toHaveBeenCalledTimes(1);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Подтвердить" })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
  await waitFor(() => expect(foldersApi.update).toHaveBeenCalledTimes(2));
  expect(vi.mocked(foldersApi.update).mock.calls[1][2].version).toBe(8);
});
