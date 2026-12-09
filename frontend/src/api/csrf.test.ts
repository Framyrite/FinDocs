import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { readCsrfToken } from "./csrf";

// Каждая проверка начинается с чистых cookies и не влияет на следующую.
function clearCookies() {
  for (const cookie of document.cookie.split(";")) {
    const name = cookie.split("=")[0].trim();

    if (name) {
      document.cookie = `${name}=; Max-Age=0; Path=/`;
    }
  }
}

beforeEach(clearCookies);
afterEach(clearCookies);

describe("Чтение CSRF из cookie", () => {
  it("читает findocs_csrf среди других cookies", () => {
    document.cookie = "theme=dark; Path=/";
    document.cookie = "findocs_csrf=csrf-test-token; Path=/";
    document.cookie = "language=ru; Path=/";

    expect(readCsrfToken()).toBe("csrf-test-token");
  });

  it("перечитывает изменённую cookie и замечает её удаление", () => {
    document.cookie = "findocs_csrf=first-token; Path=/";
    expect(readCsrfToken()).toBe("first-token");

    document.cookie = "findocs_csrf=second-token; Path=/";
    expect(readCsrfToken()).toBe("second-token");

    document.cookie = "findocs_csrf=; Max-Age=0; Path=/";
    expect(readCsrfToken()).toBeNull();
  });

  it("декодирует значение и сохраняет знаки равенства внутри токена", () => {
    document.cookie =
      `findocs_csrf=${encodeURIComponent("token=with=padding")}; Path=/`;

    expect(readCsrfToken()).toBe("token=with=padding");
  });

  it("не принимает cookie с похожим именем", () => {
    document.cookie = "other_findocs_csrf=wrong-token; Path=/";

    expect(readCsrfToken()).toBeNull();
  });

  it.each([undefined, "", "%E0%A4%A"])(
    "возвращает null при отсутствующем или некорректном значении %s",
    (value) => {
      if (value !== undefined) {
        document.cookie = `findocs_csrf=${value}; Path=/`;
      }

      expect(readCsrfToken()).toBeNull();
    },
  );
});
