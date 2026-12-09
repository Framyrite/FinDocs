// Формат OpaqueToken берём из OpenAPI: base64url, 43–64 символа.
// Проверка формата не заменяет проверку срока и действительности токена сервером.
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43,64}$/;

export function parseResetTokenFragment(fragment: string): string | null {
  if (!fragment.startsWith("#")) return null;

  const tokens = new URLSearchParams(fragment.slice(1)).getAll("token");

  if (tokens.length !== 1) return null;

  const token = tokens[0];

  if (token !== token.trim() || !TOKEN_PATTERN.test(token)) return null;

  return token;
}

// Вызывается после чтения fragment на странице сброса пароля.
// replaceState не добавляет запись в историю и сохраняет служебное состояние router.
// Query также убираем: токен из query не принимаем и не оставляем в адресе.
export function clearResetTokenFromUrl(): void {
  if (window.location.pathname !== "/set-password") return;

  window.history.replaceState(window.history.state, "", "/set-password");
}
