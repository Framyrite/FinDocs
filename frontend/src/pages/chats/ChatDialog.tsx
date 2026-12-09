import { useEffect, useRef, useState } from "react";
import type { Chat } from "../../types/api-v1";

export function ChatDialog({
  chat,
  kind,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  chat: Chat;
  kind: "rename" | "delete";
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: (title: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState(chat.title);
  const [validation, setValidation] = useState("");

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className="upload-dialog chats-dialog"
      aria-labelledby="chat-dialog-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const value = title.trim();

          if (
            kind === "rename" &&
            (Array.from(value).length < 1 || Array.from(value).length > 120)
          ) {
            setValidation("Название должно содержать от 1 до 120 символов.");
            return;
          }

          setValidation("");
          onConfirm(value);
        }}
      >
        <h2 id="chat-dialog-title">
          {kind === "rename" ? "Переименовать чат" : "Удалить чат?"}
        </h2>

        {kind === "rename" ? (
          <label>
            Название чата
            <input
              autoFocus
              value={title}
              disabled={busy}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
        ) : (
          <p>«{chat.title}» и его история будут удалены.</p>
        )}

        {(validation || error) && <p role="alert">{validation || error}</p>}

        <div className="chats-dialog-actions">
          <button
            type="button"
            className="upload-cancel-button"
            autoFocus={kind === "delete"}
            disabled={busy}
            onClick={onCancel}
          >
            Отмена
          </button>
          <button type="submit" className="upload-button" disabled={busy}>
            {busy ? "Сохраняем…" : kind === "rename" ? "Сохранить" : "Удалить"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
