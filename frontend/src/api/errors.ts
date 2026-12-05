import type { ErrorResponse } from "../types/api-v1";

// Типы полей берём из контракта.
// retryAfterSeconds — время ожидания, разобранное клиентом из ответа.
export interface ApiErrorMetadata {
  code?: ErrorResponse["error"]["code"];
  details?: ErrorResponse["error"]["details"];
  requestId?: ErrorResponse["error"]["request_id"];
  retryAfterSeconds?: number;
}

// Сервер ответил HTTP-ошибкой. Сохраняем статус и сведения для UI.
export class ApiRequestError extends Error {
  readonly status: number;
  readonly serverMessage?: string;
  readonly code?: ApiErrorMetadata["code"];
  readonly details?: ApiErrorMetadata["details"];
  readonly requestId?: ApiErrorMetadata["requestId"];
  readonly retryAfterSeconds?: number;

  constructor(
    status: number,
    message: string,
    serverMessage?: string,
    metadata: ApiErrorMetadata = {},
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.serverMessage = serverMessage;
    this.code = metadata.code;
    this.details = metadata.details;
    this.requestId = metadata.requestId;
    this.retryAfterSeconds = metadata.retryAfterSeconds;
  }
}

// HTTP-ответ не получен. Исходная ошибка остаётся в cause.
export class ApiNetworkError extends Error {
  constructor(cause: unknown) {
    super(
      "Не удалось связаться с сервером. Проверьте подключение и попробуйте ещё раз.",
      { cause },
    );
    this.name = "ApiNetworkError";
  }
}

// HTTP успешен, но формат или структура ответа не соответствует контракту.
export class ApiResponseError extends Error {
  readonly status: number;

  constructor(status: number) {
    super("Сервер вернул некорректный ответ. Попробуйте ещё раз.");
    this.name = "ApiResponseError";
    this.status = status;
  }
}

// Локальная ошибка: для защищённого действия не удалось прочитать CSRF.
// Это не HTTP 403: запрос ещё не отправлен.
export class ApiCsrfError extends Error {
  constructor() {
    super(
      "Не удалось подтвердить сессию. Обновите страницу и повторите действие.",
    );
    this.name = "ApiCsrfError";
  }
}

// Неизвестные ошибки показываем с подписью конкретного действия,
// не выводя пользователю внутренний текст исключения.
export function getApiErrorMessage(
  error: unknown,
  fallback: string,
): string {
  if (
    error instanceof ApiNetworkError ||
    error instanceof ApiResponseError ||
    error instanceof ApiCsrfError
  ) {
    return error.message;
  }

  if (error instanceof ApiRequestError) {
    return (
      error.serverMessage ||
      `Сервер вернул ошибку (HTTP ${error.status}). Попробуйте ещё раз.`
    );
  }

  return fallback;
}
