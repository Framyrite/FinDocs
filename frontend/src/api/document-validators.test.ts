import { expect, it } from "vitest";
import documentFixture from "../../../qa/contracts/fixtures/document.json";
import pageFixture from "../../../qa/contracts/fixtures/document_page.json";
import { isDocument, isDocumentPage } from "./validators-v1";

it("принимает документ и страницу документов из контрактных фикстур Q1", () => {
  expect(isDocument(documentFixture)).toBe(true);
  expect(isDocumentPage(pageFixture)).toBe(true);
});

it.each(["uploaded", "processing", "ready", "error"])(
  "принимает контрактный статус %s",
  (status) => {
    expect(
      isDocument({
        ...documentFixture,
        status,
        error_code: status === "error" ? "txt_encoding" : null,
        error_message: status === "error" ? "Не удалось прочитать файл." : null,
      }),
    ).toBe(true);
  },
);

it.each([
  { warnings: [{ code: "content_truncated" }] },
  { warnings: [{ code: "unsupported_elements_skipped" }] },
  {
    format: "pdf",
    page_count: 2,
    warnings: [{ code: "pages_without_text", pages: [2] }],
  },
  { format: "docx" },
  {
    operation: {
      kind: "reprocess",
      state: "running",
      error_code: null,
      error_message: null,
    },
  },
  {
    uploaded_by: {
      ...documentFixture.uploaded_by,
      display_name: "Удалённый пользователь",
      deleted: true,
    },
  },
  { can_delete: false },
])("принимает корректные вложенные данные и поля контракта: %j", (patch) => {
  expect(isDocument({ ...documentFixture, ...patch })).toBe(true);
});

it.each([
  { workspace_id: null },
  { folder_id: undefined },
  { filename: "" },
  { format: "xlsx" },
  { status: "done" },
  { error_code: 500 },
  { error_message: undefined },
  { size_bytes: 0 },
  { size_bytes: 1.5 },
  { page_count: -1 },
  { uploaded_by: null },
  {
    uploaded_by: {
      ...documentFixture.uploaded_by,
      deleted: "false",
    },
  },
  { can_delete: "true" },
  { updated_at: null },
  { version: 0 },
  { warnings: null },
  { warnings: [{ code: "unknown_warning" }] },
  { warnings: [{ code: "pages_without_text", pages: null }] },
  { warnings: [{ code: "pages_without_text", pages: [0] }] },
  { operation: {} },
  {
    operation: {
      kind: "reprocess",
      state: "running",
      error_code: null,
    },
  },
])("отклоняет некорректные поля документа: %j", (patch) => {
  expect(isDocument({ ...documentFixture, ...patch })).toBe(false);
});

it.each([
  null,
  [],
  { ...pageFixture, items: null },
  { ...pageFixture, items: [null] },
  { ...pageFixture, total: "1" },
  { ...pageFixture, total: -1 },
  { ...pageFixture, next_cursor: undefined },
  { ...pageFixture, next_cursor: {} },
])("отклоняет некорректную страницу: %j", (value) => {
  expect(isDocumentPage(value)).toBe(false);
});

it("принимает пустую страницу и непрозрачный курсор без его разбора", () => {
  expect(
    isDocumentPage({
      items: [],
      total: 0,
      next_cursor: null,
    }),
  ).toBe(true);

  expect(
    isDocumentPage({
      ...pageFixture,
      next_cursor: "opaque+/cursor==",
    }),
  ).toBe(true);
});
