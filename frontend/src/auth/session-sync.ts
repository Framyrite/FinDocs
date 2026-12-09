const CHANNEL_NAME = "findocs-auth-v1";
const SESSION_CHANGED = "session-changed";

// Вкладки получают только сигнал. Пользователя и сессию каждая читает с backend.
export function connectSessionSync(onChange: () => void) {
  if (typeof window.BroadcastChannel !== "function") return null;

  let channel: BroadcastChannel;

  try {
    channel = new window.BroadcastChannel(CHANNEL_NAME);
  } catch {
    // Недоступный браузерный канал не должен ломать обычную авторизацию.
    return null;
  }

  let closed = false;

  channel.onmessage = (event: MessageEvent<unknown>) => {
    if (!closed && event.data === SESSION_CHANGED) onChange();
  };

  return {
    publish() {
      if (closed) return;

      try {
        channel.postMessage(SESSION_CHANGED);
      } catch {
        // Локальное действие уже выполнено сервером; его результат сохраняем.
      }
    },

    close() {
      closed = true;
      channel.onmessage = null;
      channel.close();
    },
  };
}
