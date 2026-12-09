import { ApiRequestError, getApiErrorMessage } from "../api/errors";
import { weakPasswordMessages } from "../auth/password-policy";

export function RequestDiagnostics({
  requestId,
}: {
  requestId: string | null | undefined;
}) {
  return requestId ? (
    <details>
      <summary>Данные для поддержки</summary>
      <p>
        Код обращения: <code>{requestId}</code>
      </p>
    </details>
  ) : null;
}

// Только разрешённые сообщения и request_id; details с пользовательскими данными не выводим.
export function ApiProblem({
  failure,
  fallback,
  onRetry,
}: {
  failure: unknown;
  fallback: string;
  onRetry?: () => void;
}) {
  if (!failure) return null;
  let message = getApiErrorMessage(failure, fallback);
  if (failure instanceof ApiRequestError) {
    if (failure.code === "invalid_credentials")
      message = "Неверный текущий пароль.";
    else if (failure.code === "csrf_failed")
      message = "Не удалось подтвердить запрос. Повторите действие.";
    else if (failure.code === "version_conflict")
      message =
        "Данные изменились. Мы обновили их — проверьте значения перед сохранением.";
    else if (failure.code === "validation_error")
      message = "Проверьте введённые данные.";
    else if (failure.code === "weak_password") {
      const reason = failure.details?.reason;
      message =
        typeof reason === "string" &&
        Object.hasOwn(weakPasswordMessages, reason)
          ? weakPasswordMessages[reason]
          : "Выберите другой пароль.";
    } else if (failure.status === 403)
      message = "Недостаточно прав для этого действия.";
    else if (failure.status === 404) message = "Запрошенные данные не найдены.";
    else if (failure.status >= 500)
      message = "Сервис временно недоступен. Попробуйте позже.";
    else if (failure.status === 429)
      message = "Слишком много попыток. Попробуйте позже.";
  }
  return (
    <div role="alert" className="account-error">
      <p>{message}</p>
      {failure instanceof ApiRequestError && failure.requestId && (
        <details>
          <summary>Данные для поддержки</summary>
          <p>
            Код обращения: <code>{failure.requestId}</code>
          </p>
        </details>
      )}
      {onRetry && (
        <button
          type="button"
          className="upload-cancel-button"
          onClick={onRetry}
        >
          Повторить
        </button>
      )}
    </div>
  );
}
