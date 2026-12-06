import { expect, it } from "vitest";
import exchange from "../../../qa/contracts/fixtures/message_exchange.json";
import page from "../../../qa/contracts/fixtures/message_page.json";
import source from "../../../qa/contracts/fixtures/source_detail.json";
import {
  isMessage,
  isMessagePage,
  isSource,
  isSourceDetail,
} from "./validators-v1";

const user = exchange.user_message;
const assistant = exchange.assistant_message;

const pending = {
  ...assistant,
  generation_status: "pending",
  status: null,
  content: "",
  sources: [],
};

const failed = {
  ...pending,
  generation_status: "failed",
  error: {
    code: "llm_timeout",
    message: "Ответ не получен вовремя.",
  },
};

const hidden = {
  ...assistant,
  redacted: true,
  content: "",
  sources: [],
};

it("принимает сообщения и источник Q1, включая null-контекст очищенного run", () => {
  expect(isMessage(user)).toBe(true);
  expect(isMessage(assistant)).toBe(true);
  expect(isMessagePage(page)).toBe(true);
  expect(isSource(source)).toBe(true);
  expect(isSourceDetail(source)).toBe(true);
  expect(isSourceDetail({ ...source, context: null })).toBe(true);
});

it.each(["answered", "partial", "insufficient_info"])(
  "принимает completed/%s без включения новых возможностей генерации",
  (status) => {
    expect(isMessage({ ...assistant, status })).toBe(true);
  },
);

it.each([pending, failed, hidden])(
  "принимает корректное состояние ответа %j",
  (value) => {
    expect(isMessage(value)).toBe(true);
  },
);

it.each([
  { ...hidden, content: "Прежний секретный текст" },
  { ...hidden, sources: assistant.sources },
  { ...pending, content: assistant.content },
  { ...pending, sources: assistant.sources },
  { ...pending, status: "answered" },
  { ...pending, error: failed.error },
  { ...failed, content: assistant.content },
  { ...failed, sources: assistant.sources },
  { ...failed, error: null },
  { ...failed, error: { code: "unknown", message: "Ошибка" } },
  { ...failed, error: { code: "llm_timeout", message: null } },
  { ...assistant, status: null },
  { ...assistant, sources: null },
  { ...assistant, redacted: "true" },
  { ...assistant, generation_status: "unknown" },
  { ...assistant, reply_to_id: null },
  { ...assistant, seq: 1 },
  { ...assistant, updated_at: null },
  { ...assistant, error: failed.error },
  { ...assistant, sources: Array.from({ length: 11 }, () => source) },
])(
  "не пропускает противоречивое или некорректное состояние ответа %j",
  (value) => {
    expect(isMessage(value)).toBe(false);
  },
);

it.each([
  { ...user, scope: null },
  { ...user, scope: { type: "documents", document_ids: [] } },
  { ...user, scope: { type: "documents", document_ids: [null] } },
  { ...user, use_history: "false" },
  { ...user, role: "system" },
  { ...user, content: null },
  { ...user, seq: 0 },
])("отклоняет некорректный вопрос %j", (value) => {
  expect(isMessage(value)).toBe(false);
});

it("сохранённый scope не заменяется текущим списком документов", () => {
  expect(isMessage({ ...user, scope: { type: "workspace" } })).toBe(true);

  expect(
    isMessage({
      ...user,
      scope: {
        type: "documents",
        document_ids: ["deleted-document"],
      },
    }),
  ).toBe(true);
});

it.each([
  { quote: null },
  { location: null },
  { location_label: null },
  { document_id: "" },
  { start_char: -1 },
  { end_char: 0 },
  { start_char: 245, end_char: 120 },
  { location: { kind: "txt", start_char: 0, end_char: 0 } },
  { availability: "deleted" },
  { format: "txt", location: { kind: "pdf", page: 1, table: null } },
])("отклоняет некорректный источник %j", (patch) => {
  expect(isSource({ ...source, ...patch })).toBe(false);
});

it("проверяет обязательную структуру контекста", () => {
  const withoutContext: Partial<typeof source> = { ...source };
  delete withoutContext.context;

  expect(isSourceDetail(withoutContext)).toBe(false);
  expect(
    isSourceDetail({
      ...source,
      context: { before: null, after: "" },
    }),
  ).toBe(false);
});

it.each([
  null,
  [],
  { items: null, next_cursor: null },
  { items: [{}], next_cursor: null },
  { items: [] },
  { items: [], next_cursor: 123 },
])("отклоняет повреждённую страницу %j", (value) => {
  expect(isMessagePage(value)).toBe(false);
});

it("принимает пустую историю с курсором", () => {
  expect(isMessagePage({ items: [], next_cursor: "opaque+/==" })).toBe(true);
});

it.each([
  {
    format: "pdf",
    location: { kind: "pdf", page: 1, table: null },
  },
  {
    format: "docx",
    location: {
      kind: "docx",
      paragraph: 1,
      section: [],
      table: null,
    },
  },
  {
    format: "docx",
    location: {
      kind: "docx",
      paragraph: null,
      section: ["Расчёты"],
      table: { table: 1, row: 1 },
    },
  },
  { availability: "reprocessed" },
])(
  "читает остальные контрактные формы источника без включения функций Beta",
  (patch) => {
    expect(isSource({ ...source, ...patch })).toBe(true);
  },
);

it.each([
  {
    format: "pdf",
    location: { kind: "pdf", page: 0, table: null },
  },
  {
    format: "pdf",
    location: {
      kind: "pdf",
      page: 1,
      table: { table: 1, row: 0 },
    },
  },
  {
    format: "docx",
    location: {
      kind: "docx",
      paragraph: 1,
      section: null,
      table: null,
    },
  },
  {
    format: "docx",
    location: {
      kind: "docx",
      paragraph: 0,
      section: [],
      table: null,
    },
  },
])("отклоняет повреждённую контрактную позицию источника", (patch) => {
  expect(isSource({ ...source, ...patch })).toBe(false);
});

it("сохранённые папки проходят только проверку формы истории", () => {
  const scope = {
    type: "folders",
    folder_ids: ["old-folder"],
    include_subfolders: false,
  };

  expect(isMessage({ ...user, scope })).toBe(true);

  expect(isMessage({ ...user, scope: { ...scope, folder_ids: [] } })).toBe(
    false,
  );

  expect(
    isMessage({
      ...user,
      scope: { ...scope, include_subfolders: null },
    }),
  ).toBe(false);
});

it("отклоняет превышение контрактного количества ID в scope", () => {
  expect(
    isMessage({
      ...user,
      scope: {
        type: "documents",
        document_ids: Array(101).fill("document"),
      },
    }),
  ).toBe(false);
});

it("страница может начинаться ответом на вопрос из более старой страницы", () => {
  expect(isMessagePage({ items: [assistant], next_cursor: "older" })).toBe(
    true,
  );
});
