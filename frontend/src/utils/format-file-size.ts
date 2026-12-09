// Двоичные единицы: 1 КиБ = 1024 байта, 1 МиБ = 1024 КиБ.
export function formatFileSize(bytes: number): string {
  if (bytes < 1024 * 1024) {
    return `${Math.ceil(bytes / 1024).toLocaleString("ru-RU")} КиБ`;
  }
  return `${(bytes / (1024 * 1024)).toLocaleString("ru-RU", {
    maximumFractionDigits: 2,
  })} МиБ`;
}
