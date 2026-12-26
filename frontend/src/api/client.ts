import { notifyWorkspaceInvalidated } from "../workspaces/workspace-events";
import { API_BASE_URL, USE_MOCK } from "./config";
import { CSRF_HEADER_NAME, readCsrfToken } from "./csrf";
import {
  ApiCsrfError,
  ApiNetworkError,
  ApiRequestError,
  ApiResponseError,
  type ApiErrorMetadata,
} from "./errors";
import { notifySessionExpired } from "./session-events";
import { getDownloadFilename } from "./download";
import type { DownloadedFile } from "./download";

// Сохраняем существующие импорты компонентов и тестов из ./client.
// Классы общие для реального клиента и mock.
export {
  ApiCsrfError,
  ApiNetworkError,
  ApiRequestError,
  ApiResponseError,
  getApiErrorMessage,
} from "./errors";

const GUEST_POST_PATHS = new Set([
  "/v1/auth/register",
  "/v1/auth/login",
  "/v1/auth/password/set",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function readRetryAfter(
  response: Response,
  details?: ApiErrorMetadata["details"],
) {
  const value = response.headers.get("Retry-After")?.trim();

  if (value) {
    if (/^\d+$/.test(value) && Number.isSafeInteger(Number(value))) {
      return Number(value);
    }

    // Retry-After допускает также HTTP-date, начинающуюся с дня недели.
    if (/^[a-z]/i.test(value)) {
      const seconds = Math.ceil((Date.parse(value) - Date.now()) / 1000);

      if (Number.isFinite(seconds)) {
        return Math.max(0, seconds);
      }
    }
  }

  const seconds = details?.retry_after_seconds;

  return typeof seconds === "number" &&
    Number.isSafeInteger(seconds) &&
    seconds >= 0
    ? seconds
    : undefined;
}

// Общая отправка запроса и обработка HTTP-ошибок для JSON и файлов.
async function requestResponse(
  endpoint: string,
  options: RequestInit = {},
): Promise<Response> {
  if (!API_BASE_URL) {
    throw new Error(
      "Не задан адрес API. Укажите VITE_API_BASE_URL и пересоберите frontend.",
    );
  }

  const url = `${API_BASE_URL}${endpoint}`;
  const isV1 = endpoint.startsWith("/v1/");
  const method = (options.method || "GET").toUpperCase();
  const path = endpoint.split("?")[0].replace(/\/+$/, "");
  const headers = new Headers(options.headers);

  if (isV1) {
    // Сессию и CSRF нельзя отправлять на другой origin.
    if (new URL(url, window.location.href).origin !== window.location.origin) {
      throw new Error(
        "API v1 должен использовать тот же origin. Проверьте адрес API.",
      );
    }

    // Не используем токен, который вызывающий код мог сохранить ранее.
    headers.delete(CSRF_HEADER_NAME);

    const isSafe = ["GET", "HEAD", "OPTIONS"].includes(method);
    const isGuest = method === "POST" && GUEST_POST_PATHS.has(path);

    if (!isSafe && !isGuest) {
      const token = readCsrfToken();

      if (!token) {
        throw new ApiCsrfError();
      }

      headers.set(CSRF_HEADER_NAME, token);
    }
  }

  let response: Response;

  try {
    const init: RequestInit = {
      ...options,
      headers,

      // Cookie сессии отправляет браузер. HttpOnly cookie в JS не читается.
      // Запрещаем перенаправления, чтобы не переслать тело запроса
      // или CSRF-токен по чужому Location.
      ...(isV1
        ? ({
            credentials: "same-origin",
            cache: "no-store",
            redirect: "error",
          } as const)
        : {}),
    };

    if (isV1 && USE_MOCK) {
      // Заглушка выбирается явно. Сбой настоящего API не включает её.
      const { authMockRequest } = await import("../mocks/auth-v1");
      response = await authMockRequest(endpoint, init);
    } else {
      response = await fetch(url, init);
    }
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiNetworkError(error);
  }

  if (!response.ok) {
    let errorMessage = `API error: ${response.status} ${response.statusText}`;
    let serverMessage: string | undefined;

    const metadata: ApiErrorMetadata = {
      requestId: response.headers.get("X-Request-ID") || undefined,
    };

    try {
      const data: unknown = await response.json();

      if (isRecord(data) && isRecord(data.error)) {
        const body = data.error;

        if (
          typeof body.code === "string" &&
          body.code.trim() &&
          typeof body.message === "string" &&
          body.message.trim()
        ) {
          serverMessage = body.message;
          errorMessage = `${body.code}: ${body.message}`;
          metadata.code = body.code;

          if (isRecord(body.details)) {
            metadata.details = body.details;
          }

          if (typeof body.request_id === "string" && body.request_id.trim()) {
            metadata.requestId = body.request_id;
          }
        }
      }
    } catch (error) {
      if (isAbortError(error)) throw error;

      // Неверное тело ошибки не отменяет уже полученный HTTP-код.
    }

    metadata.retryAfterSeconds = readRetryAfter(response, metadata.details);

    // Потерю сессии определяет код ошибки, а не любой HTTP 401.
    // invalid_credentials остаётся ошибкой конкретной операции.
    if (
      isV1 &&
      response.status === 401 &&
      (metadata.code === "unauthenticated" ||
        metadata.code === "session_expired") &&
      !GUEST_POST_PATHS.has(path) &&
      !options.signal?.aborted
    ) {
      notifySessionExpired();
    }

    // Изменение доступа к содержимому требует перепроверки пространства.
    // GET самого пространства обрабатывает его загрузчик: исключаем цикл reload.
    const workspacePath = path.match(/^\/v1\/workspaces\/([^/]+)(\/.*)?$/);
    if (
      workspacePath &&
      !options.signal?.aborted &&
      !(method === "GET" && !workspacePath[2])
    ) {
      const accessLost =
        response.status === 404 && metadata.code === "workspace_not_found";
      if (
        accessLost ||
        (response.status === 409 && metadata.code === "workspace_archived") ||
        (response.status === 403 && metadata.code === "forbidden")
      ) {
        try {
          const workspaceId = decodeURIComponent(workspacePath[1]);
          notifyWorkspaceInvalidated({ workspaceId, accessLost });
        } catch {
          // Некорректный escape в пути не должен подменять исходную HTTP-ошибку.
        }
      }
    }

    // Никаких автоматических повторов: решение принимает соответствующий UI.
    throw new ApiRequestError(
      response.status,
      errorMessage,
      serverMessage,
      metadata,
    );
  }

  return response;
}

export async function request<T>(
  endpoint: string,
  options: RequestInit = {},
  validate?: (value: unknown) => value is T,
): Promise<T> {
  const response = await requestResponse(endpoint, options);

  if (response.status === 204) {
    if (validate) {
      throw new ApiResponseError(response.status);
    }

    return undefined as T;
  }

  const contentType = (response.headers.get("Content-Type") || "")
    .split(";")[0]
    .trim()
    .toLowerCase();

  const isJson =
    contentType === "application/json" ||
    (contentType.startsWith("application/") && contentType.endsWith("+json"));

  if (!isJson) {
    throw new ApiResponseError(response.status);
  }

  let data: unknown;

  try {
    data = await response.json();
  } catch (error) {
    if (isAbortError(error)) throw error;

    throw new ApiResponseError(response.status);
  }

  // Проверки обязательных полей из API-методов остаются в силе.
  if (!isRecord(data) || (validate && !validate(data))) {
    throw new ApiResponseError(response.status);
  }

  return data as T;
}

// Только полное скачивание: частичный ответ 206 нельзя сохранять как оригинал.
// Для операций без тела принимаем только контрактный HTTP 204.
export async function requestEmpty(
  endpoint: string,
  options: RequestInit = {},
): Promise<void> {
  const response = await requestResponse(endpoint, options);
  if (response.status !== 204) throw new ApiResponseError(response.status);
}

export async function requestFile(
  endpoint: string,
  options: RequestInit = {},
): Promise<DownloadedFile> {
  const response = await requestResponse(endpoint, options);
  options.signal?.throwIfAborted();

  const contentType = (response.headers.get("Content-Type") || "")
    .split(";")[0]
    .trim()
    .toLowerCase();

  const filename = getDownloadFilename(
    response.headers.get("Content-Disposition"),
  );

  // HTML от dev-сервера или JSON ошибки с HTTP 200 не сохраняем как документ.
  if (
    response.status !== 200 ||
    contentType !== "application/octet-stream" ||
    !filename
  ) {
    throw new ApiResponseError(response.status);
  }

  let blob: Blob;

  try {
    blob = await response.blob();
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiNetworkError(error);
  }

  // Смена пользователя могла произойти во время чтения тела ответа.
  options.signal?.throwIfAborted();

  if (blob.size === 0) throw new ApiResponseError(response.status);

  return { blob, filename };
}

// Интервал PDF.js полуоткрытый, а HTTP Range включает последний байт.
export async function requestPdfRange(
  workspaceId: string,
  documentId: string,
  begin: number,
  end: number,
  signal: AbortSignal,
) {
  signal.throwIfAborted();
  const response = await requestResponse(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/documents/${encodeURIComponent(documentId)}/original`,
    { signal, headers: { Range: `bytes=${begin}-${end - 1}` } },
  );
  signal.throwIfAborted();
  const range = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(
    response.headers.get("Content-Range") ?? "",
  );
  const size = Number(range?.[3]);
  const stop = Math.min(end, size);
  if (
    response.status !== 206 ||
    response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !==
      "application/octet-stream" ||
    !range ||
    !Number.isSafeInteger(size) ||
    size > 50 * 1024 * 1024 ||
    stop <= begin ||
    Number(range[1]) !== begin ||
    Number(range[2]) !== stop - 1
  ) {
    await response.body?.cancel().catch(() => undefined);
    throw new ApiResponseError(response.status);
  }

  let bytes: Uint8Array;
  try {
    bytes = new Uint8Array(await response.arrayBuffer());
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiNetworkError(error);
  }
  signal.throwIfAborted();
  if (bytes.length !== stop - begin)
    throw new ApiResponseError(response.status);
  return { size, bytes };
}
