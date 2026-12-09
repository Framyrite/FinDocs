import { useEffect, useId, useState } from "react";

interface RecoveryCodeProps {
  code: string;
  onConfirm: () => void;
  concealed?: boolean;
}

// Код хранится у страницы, создавшей его. Этот компонент не сохраняет его
// в localStorage, sessionStorage, URL или общем состоянии авторизации.
export function RecoveryCode({
  code,
  onConfirm,
  concealed = false,
}: RecoveryCodeProps) {
  const id = useId();
  const [saved, setSaved] = useState(false);
  const [copyMessage, setCopyMessage] = useState("");

  // Браузер предупреждает при обновлении или закрытии страницы,
  // пока пользователь не подтвердил сохранение кода.
  useEffect(() => {
    if (saved) return;

    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };

    window.addEventListener("beforeunload", warnBeforeUnload);

    return () => {
      window.removeEventListener("beforeunload", warnBeforeUnload);
    };
  }, [saved]);

  async function copyCode() {
    try {
      await navigator.clipboard.writeText(code);
      setCopyMessage("Код скопирован.");
    } catch {
      // Clipboard может быть недоступен. Код остаётся доступен для выделения.
      setCopyMessage("Выделите код и скопируйте вручную.");
    }
  }

  // При перепроверке убираем код из DOM, сохраняя подтверждение и предупреждение.
  if (concealed) return null;

  return (
    <section className="fd-auth-result" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>Сохраните код восстановления</h2>

      <p>
        Он понадобится, если вы забудете пароль. Этот код показывается один раз
        — сохраните его в безопасном месте.
      </p>

      <code aria-label="Код восстановления">{code}</code>

      <button
        type="button"
        className="fd-auth-secondary"
        onClick={() => void copyCode()}
      >
        Скопировать код
      </button>

      <p className="fd-auth-copy-status" role="status">
        {copyMessage}
      </p>

      <label>
        <input
          type="checkbox"
          checked={saved}
          onChange={(event) => setSaved(event.target.checked)}
        />
        Код восстановления сохранён
      </label>

      <button
        type="button"
        className="fd-auth-submit"
        disabled={!saved}
        onClick={onConfirm}
      >
        Продолжить
      </button>
    </section>
  );
}
