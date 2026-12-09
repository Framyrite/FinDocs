import { expect, it } from "vitest";
import chatFixture from "../../../qa/contracts/fixtures/chat.json";
import pageFixture from "../../../qa/contracts/fixtures/chat_page.json";
import { isChat, isChatPage } from "./validators-v1";

it("принимает чат и страницу из контрактных фикстур Q1", () => {
  expect(isChat(chatFixture)).toBe(true);
  expect(isChatPage(pageFixture)).toBe(true);
});

it("принимает новый чат без сообщений и архивный чат с ручным заголовком", () => {
  expect(
    isChat({
      ...chatFixture,
      title_source: "default",
      last_message_at: null,
    }),
  ).toBe(true);

  expect(
    isChat({
      ...chatFixture,
      title_source: "user",
      status: "archived",
      version: 2,
    }),
  ).toBe(true);
});

it.each([
  { id: "" },
  { workspace_id: null },
  { title: null },
  { title: " " },
  { title_source: "unknown" },
  { status: "deleted" },
  { generating: "false" },
  { created_at: null },
  { updated_at: null },
  { last_message_at: 123 },
  { version: 0 },
  { version: 1.5 },
  { version: Number.NaN },
])("отклоняет некорректный чат: %j", (patch) => {
  expect(isChat({ ...chatFixture, ...patch })).toBe(false);
});

it.each([
  null,
  [],
  { items: null, next_cursor: null },
  { items: [{}], next_cursor: null },
  { items: [] },
  { items: [], next_cursor: 123 },
])("отклоняет некорректную страницу: %j", (value) => {
  expect(isChatPage(value)).toBe(false);
});

it("принимает пустую страницу и непрозрачный курсор", () => {
  expect(isChatPage({ items: [], next_cursor: "opaque+/cursor==" })).toBe(true);
});
