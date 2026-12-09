// Событие не содержит пользовательских данных или токенов.
// Клиент сообщает о потере сессии, а auth-слой очищает своё состояние.
const listeners = new Set<() => void>();

export function onSessionExpired(listener: () => void): () => void {
  listeners.add(listener);

  return () => {
    listeners.delete(listener);
  };
}

export function notifySessionExpired(): void {
  for (const listener of listeners) listener();
}
