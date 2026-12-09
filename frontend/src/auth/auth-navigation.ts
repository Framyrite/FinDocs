// В Alpha возвращаем пользователя только на известные приватные маршруты.
// UUID соответствует форме из OpenAPI; query и fragment здесь не сохраняются.
const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const PRIVATE_PATH = new RegExp(`^/w/${UUID}/(?:library|chats(?:/${UUID})?)$`);

function isPrivatePath(path: string): boolean {
  return (
    path === path.trim() && (path === "/account" || PRIVATE_PATH.test(path))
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

// После входа дополнительно проверяем принадлежность пути личному workspace.
// Недоверенное значение может прийти из history.state, поэтому принимаем unknown.
export function getSafeReturnPath(
  candidate: unknown,
  workspaceId: string,
): string {
  const fallback = getPersonalLibraryPath(workspaceId);
  const prefix = `/w/${encodeURIComponent(workspaceId)}/`;

  if (
    typeof candidate === "string" &&
    isPrivatePath(candidate) &&
    (candidate === "/account" || candidate.startsWith(prefix))
  ) {
    return candidate;
  }

  return fallback;
}
