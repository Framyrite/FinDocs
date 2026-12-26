// Единственное контрактное исключение для временного хранения токена гостя.
// Данные документов, пароли и recovery code здесь не сохраняются.
const KEY = "findocs.pending-invitation";
let memory: string | null = null;
const cleared = new Set<() => void>();
export function onInvitationCleared(listener: () => void): () => void {
  cleared.add(listener);
  return () => {
    cleared.delete(listener);
  };
}
export const isInvitationToken = (value: string) =>
  /^[A-Za-z0-9_-]{43,64}$/.test(value);
export function readPendingInvitation(): string {
  try {
    const value = sessionStorage.getItem(KEY);
    if (value && isInvitationToken(value)) return value;
  } catch {
    /* При запрете sessionStorage токен живёт только в памяти вкладки. */
  }
  return memory ?? "";
}
export function rememberPendingInvitation(token: string): void {
  if (!isInvitationToken(token)) return;
  memory = token;
  try {
    sessionStorage.setItem(KEY, token);
  } catch {
    /* Без постоянного fallback. */
  }
}
export function clearPendingInvitation(): void {
  memory = null;
  for (const listener of cleared) listener();
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* Storage может быть недоступен. */
  }
}
