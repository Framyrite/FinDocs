// Сохраняем локальный Blob, не открывая оригинал в новой вкладке.
export function saveFile(
  blob: Blob,
  filename: string,
  signal?: AbortSignal,
): void {
  signal?.throwIfAborted();

  const url = URL.createObjectURL(blob);
  let link: HTMLAnchorElement | null = null;

  try {
    link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.hidden = true;

    document.body.append(link);
    link.click();
  } finally {
    link?.remove();

    // Не отзываем URL до того, как браузер начнёт скачивание.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
