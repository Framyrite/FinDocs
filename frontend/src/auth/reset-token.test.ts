import { afterEach, describe, expect, it } from "vitest";
import { clearResetTokenFromUrl, parseResetTokenFragment } from "./reset-token";

const token = "a".repeat(43);

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("Токен сброса пароля", () => {
  it.each([token, "A_9-".repeat(16)])(
    "читает токен допустимого формата из fragment",
    (value) => {
      expect(parseResetTokenFragment(`#token=${value}`)).toBe(value);
    },
  );

  it.each([
    "",
    "#",
    `?token=${token}`,
    `token=${token}`,
    "#other=value",
    "#token=",
    `#token=${"a".repeat(42)}`,
    `#token=${"a".repeat(65)}`,
    `#token=${"a".repeat(42)}%2F`,
    `#token=${token}&token=${token}`,
    `#token=${token}%0A`,
    "#token=%E0%A4%A",
  ])("не принимает отсутствующий или некорректный fragment: %s", (fragment) => {
    expect(parseResetTokenFragment(fragment)).toBeNull();
  });

  it("очищает адрес, сохраняя состояние router и длину истории", () => {
    const state = { idx: 2, key: "router-key", usr: null };

    window.history.replaceState(
      state,
      "",
      `/set-password?token=wrong#token=${token}`,
    );

    const length = window.history.length;
    const captured = parseResetTokenFragment(window.location.hash);

    clearResetTokenFromUrl();

    expect(captured).toBe(token);
    expect(window.location.pathname).toBe("/set-password");
    expect(window.location.search).toBe("");
    expect(window.location.hash).toBe("");
    expect(window.history.state).toEqual(state);
    expect(window.history.length).toBe(length);

    clearResetTokenFromUrl();

    expect(window.location.pathname).toBe("/set-password");
  });

  it("не принимает токен из query и удаляет его из адреса", () => {
    window.history.replaceState(null, "", `/set-password?token=${token}`);

    expect(parseResetTokenFragment(window.location.hash)).toBeNull();

    clearResetTokenFromUrl();

    expect(window.location.search).toBe("");
  });

  it("не меняет адрес другой страницы", () => {
    window.history.replaceState(null, "", "/login?from=test#section");

    clearResetTokenFromUrl();

    expect(
      window.location.pathname + window.location.search + window.location.hash,
    ).toBe("/login?from=test#section");
  });
});
