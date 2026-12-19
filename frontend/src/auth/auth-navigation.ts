// Возвращаем пользователя только на известные приватные маршруты.
// UUID соответствует форме из OpenAPI; query и fragment здесь не сохраняются.
const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const PRIVATE_PATH = new RegExp(
  `^/w/${UUID}/(?:library|settings|chats(?:/${UUID})?)$`,
);

function isPrivatePath(path: string): boolean {
  return (
    path === path.trim() &&
    (path === "/invite" ||
      path === "/account" ||
      path === "/workspaces/new" ||
      PRIVATE_PATH.test(path))
  );
}

export function getPersonalLibraryPath(workspaceId: string): string {
  return `/w/${encodeURIComponent(workspaceId)}/library`;
}

// Пока пользователь не вошёл, сохраняем только путь, без вопросов и других данных.
export function getLoginReturnState(
  pathname: string,
): { returnTo: string } | undefined {
  return isPrivatePath(pathname) ? { returnTo: pathname } : undefined;
}

// Доступ к личному или общему пространству проверяет WorkspaceBoundary через API.
// Недоверенное значение может прийти из history.state, поэтому принимаем unknown.
export function getSafeReturnPath(
  candidate: unknown,
  workspaceId: string,
): string {
  const fallback = getPersonalLibraryPath(workspaceId);

  if (typeof candidate === "string" && isPrivatePath(candidate)) {
    return candidate;
  }

  return fallback;
}
