export const MAX_TXT_SIZE_BYTES = 10 * 1024 * 1024;

// Общая проверка для окна загрузки и обработчика отправки.
// Содержимое файла и окончательные квоты проверяет backend.
export function getUploadFileError(file: File): string | null {
  if (!file.name.toLowerCase().endsWith(".txt")) {
    return "Поддерживаются только файлы TXT.";
  }

  if (file.size === 0) {
    return "Файл пустой. Выберите файл с текстом.";
  }

  if (file.size > MAX_TXT_SIZE_BYTES) {
    return "Размер файла превышает 10 МиБ.";
  }

  return null;
}
