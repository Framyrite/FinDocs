const limits = { txt: 10, pdf: 50, docx: 20 } as const;

export function getUploadFileError(file: File): string | null {
  const format = file.name.includes(".")
    ? file.name.split(".").pop()?.toLowerCase()
    : undefined;
  if (format !== "txt" && format !== "pdf" && format !== "docx")
    return "Поддерживаются файлы TXT, PDF и DOCX.";
  if (file.size === 0) return "Файл пустой. Выберите файл с текстом.";
  if (file.size > limits[format] * 1024 * 1024)
    return `Размер файла превышает ${limits[format]} МиБ.`;
  return null;
}
