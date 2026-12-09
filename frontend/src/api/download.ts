// Это результат чтения бинарного ответа, а не новый JSON DTO сервера.
export interface DownloadedFile {
  blob: Blob;
  filename: string;
}

function safeFilename(value: string): string | null {
  // Заголовок задаёт имя файла, но не путь на компьютере пользователя.
  const basename = value.split(/[\\/]/).at(-1) ?? "";
  const name = basename
    .replace(/[\p{Cc}\u202a-\u202e\u2066-\u2069<>:"|?*]/gu, "_")
    .trim()
    .replace(/[. ]+$/g, "");

  if (!name) return null;

  // Имена устройств Windows нельзя использовать как обычные имена файлов.
  return /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name)
    ? `_${name}`
    : name;
}

export function getDownloadFilename(header: string | null): string | null {
  if (!header || header.split(";")[0].trim().toLowerCase() !== "attachment") {
    return null;
  }

  // Учитываем кавычки: точка с запятой внутри filename — часть имени.
  const parameters = new Map<string, string>();
  const pattern =
    /;\s*([!#$%&'*+.^_`|~0-9a-z-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)/gi;

  let match: RegExpExecArray | null;

  while ((match = pattern.exec(header)) !== null) {
    const key = match[1].toLowerCase();
    const raw = match[2].trim();

    if (parameters.has(key)) return null;
    if (raw.startsWith('"') && !raw.endsWith('"')) return null;

    const value = raw.startsWith('"')
      ? raw.slice(1, -1).replace(/\\(.)/g, "$1")
      : raw;

    parameters.set(key, value);
  }

  // RFC 5987: корректный UTF-8 filename* имеет приоритет над ASCII filename.
  const extended = parameters.get("filename*");
  const utf8 = extended?.match(/^utf-8'[^']*'(.*)$/i);

  if (utf8) {
    try {
      const name = safeFilename(decodeURIComponent(utf8[1]));
      if (name) return name;
    } catch {
      // Повреждённое UTF-8 значение не мешает использовать ASCII fallback.
    }
  }

  const fallback = parameters.get("filename");
  return fallback === undefined ? null : safeFilename(fallback);
}
