import { describe, expect, it } from "vitest";
import {
  getLoginReturnState,
  getPersonalLibraryPath,
  getSafeReturnPath,
} from "./auth-navigation";

const workspaceId = "22222222-2222-4222-8222-222222222222";
const otherWorkspaceId = "33333333-3333-4333-8333-333333333333";
const chatId = "44444444-4444-4444-8444-444444444444";
const library = `/w/${workspaceId}/library`;
const chat = `/w/${workspaceId}/chats/${chatId}`;

describe("Возврат после входа", () => {
  it("строит адрес личной библиотеки", () => {
    expect(getPersonalLibraryPath(workspaceId)).toBe(library);
  });

  it.each([library, chat, `/w/${workspaceId}/chats`, "/account"])(
    "сохраняет известный приватный путь %s",
    (path) => {
      expect(getLoginReturnState(path)).toEqual({ returnTo: path });
      expect(getSafeReturnPath(path, workspaceId)).toBe(path);
    },
  );

  it("сохраняет путь общего workspace для последующей серверной проверки", () => {
    const path = `/w/${otherWorkspaceId}/chats/${chatId}`;

    expect(getLoginReturnState(path)).toEqual({ returnTo: path });
    expect(getSafeReturnPath(path, workspaceId)).toBe(path);
  });

  it.each([
    `${library}\n`,
    "https://example.com",
    "//example.com",
    "/\\example.com",
    "javascript:alert(1)",
    "/login",
    "/register",
    "/set-password#token=secret",
    "/account?email=private",
    "/account#token=secret",
    "/account/",
    `${library}?question=private`,
    `${chat}#token=secret`,
    `/w/${workspaceId}/library/../chats/${chatId}`,
    `/w/${workspaceId}/chats/not-a-uuid`,
    `/w/${workspaceId}/library%2fextra`,
  ])("отбрасывает недопустимый путь %s", (path) => {
    expect(getLoginReturnState(path)).toBeUndefined();
    expect(getSafeReturnPath(path, workspaceId)).toBe(library);
  });

  it.each([undefined, null, 123, {}, [chat]])(
    "отбрасывает значение неверного типа: %j",
    (candidate) => {
      expect(getSafeReturnPath(candidate, workspaceId)).toBe(library);
    },
  );
});
