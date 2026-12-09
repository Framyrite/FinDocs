// Это отдельная доступная JavaScript cookie, а не HttpOnly cookie сессии.
const CSRF_COOKIE_NAME = "findocs_csrf";
export const CSRF_HEADER_NAME = "X-CSRF-Token";

export function readCsrfToken(): string | null {
  const prefix = `${CSRF_COOKIE_NAME}=`;
  const cookie = document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(prefix));

  if (!cookie) return null;

  try {
    // Перечитываем cookie при каждом вызове: после смены сессии или
    // csrf_failed нельзя продолжать использовать закэшированный токен.
    const token = decodeURIComponent(cookie.slice(prefix.length));
    return token || null;
  } catch {
    // Повреждённое значение cookie не должно приводить к падению интерфейса.
    return null;
  }
}
