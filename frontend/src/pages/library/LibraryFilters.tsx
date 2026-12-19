import { useState } from "react";
import type { FormEvent } from "react";
import type { DocumentFilters } from "../../hooks/useDocumentList";

interface Props {
  onChange: (filters: DocumentFilters) => void;
}

// Конечный день включён целиком: created_to — исключающая граница.
// Границы дня переводим из часового пояса браузера в UTC.
function boundary(value: string, nextDay = false) {
  if (!value) return undefined;

  const date = new Date(`${value}T00:00:00`);

  if (nextDay) date.setDate(date.getDate() + 1);

  return date.toISOString();
}

export function LibraryFilters({ onChange }: Props) {
  const [format, setFormat] = useState<
    NonNullable<DocumentFilters["format"]> | ""
  >("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<
    NonNullable<DocumentFilters["status"]> | ""
  >("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [sort, setSort] =
    useState<NonNullable<DocumentFilters["sort"]>>("created_at");
  const [order, setOrder] =
    useState<NonNullable<DocumentFilters["order"]>>("desc");
  const [error, setError] = useState("");

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (from && to && from > to) {
      setError("Начало периода не может быть позже его окончания.");
      return;
    }

    setError("");

    onChange({
      format: format || undefined,
      q: query.trim() || undefined,
      status: status || undefined,
      created_from: boundary(from),
      created_to: boundary(to, true),
      sort,
      order,
    });
  }

  function reset() {
    setFormat("");
    setQuery("");
    setStatus("");
    setFrom("");
    setTo("");
    setSort("created_at");
    setOrder("desc");
    setError("");

    onChange({});
  }

  return (
    <form
      className="library-filters"
      onSubmit={apply}
      aria-label="Фильтры документов"
    >
      <label className="library-search">
        Название
        <input
          type="search"
          value={query}
          maxLength={100}
          placeholder="Поиск по названию документа"
          onChange={(event) => setQuery(event.target.value)}
        />
      </label>

      <label>
        Формат
        <select
          value={format}
          onChange={(event) => setFormat(event.target.value as typeof format)}
        >
          <option value="">Все форматы</option>
          {(["txt", "pdf", "docx"] as const).map((f) => (
            <option key={f} value={f}>
              {f.toUpperCase()}
            </option>
          ))}
        </select>
      </label>
      <label>
        Статус
        <select
          value={status}
          onChange={(event) => setStatus(event.target.value as typeof status)}
        >
          <option value="">Все статусы</option>
          <option value="uploaded">В очереди</option>
          <option value="processing">Обрабатывается</option>
          <option value="ready">Готов</option>
          <option value="error">Ошибка</option>
        </select>
      </label>

      <label>
        Загружено с
        <input
          type="date"
          value={from}
          max="9999-12-30"
          onChange={(event) => setFrom(event.target.value)}
        />
      </label>

      <label>
        Загружено по
        <input
          type="date"
          value={to}
          max="9999-12-30"
          onChange={(event) => setTo(event.target.value)}
        />
      </label>

      <label>
        Сортировка
        <select
          value={sort}
          onChange={(event) => setSort(event.target.value as typeof sort)}
        >
          <option value="created_at">По дате загрузки</option>
          <option value="filename">По названию</option>
          <option value="size_bytes">По размеру</option>
        </select>
      </label>

      <label>
        Порядок
        <select
          value={order}
          onChange={(event) => setOrder(event.target.value as typeof order)}
        >
          <option value="desc">По убыванию</option>
          <option value="asc">По возрастанию</option>
        </select>
      </label>

      <button className="upload-cancel-button" type="submit">
        Применить
      </button>

      <button className="upload-cancel-button" type="button" onClick={reset}>
        Сбросить
      </button>

      {error && (
        <p role="alert" className="document-error">
          {error}
        </p>
      )}
    </form>
  );
}
