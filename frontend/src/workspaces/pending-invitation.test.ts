import { afterEach, expect, it, vi } from "vitest";
import {
  clearPendingInvitation,
  readPendingInvitation,
  rememberPendingInvitation,
} from "./pending-invitation";
afterEach(() => {
  vi.restoreAllMocks();
  clearPendingInvitation();
  sessionStorage.clear();
});
it("при запрете sessionStorage хранит гостевой токен только в памяти вкладки", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("denied", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("denied", "SecurityError");
  });
  const token = "a".repeat(43);
  rememberPendingInvitation(token);
  expect(readPendingInvitation()).toBe(token);
  clearPendingInvitation();
  expect(readPendingInvitation()).toBe("");
});
it("отклоняет значение, не соответствующее OpaqueToken", () => {
  rememberPendingInvitation("short");
  expect(readPendingInvitation()).toBe("");
});
