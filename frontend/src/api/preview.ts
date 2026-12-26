import type { components } from "../types/api.gen";
import { request } from "./client";

export type PreviewInfo = components["schemas"]["PreviewInfo"];
export type PreviewBlock = components["schemas"]["PreviewBlock"];
export type PreviewBlockPage = components["schemas"]["PreviewBlockPage"];

type Query = {
  run_id: string;
  around_block?: string;
  page?: number;
  cursor?: string;
  limit?: number;
};
const record = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const id = (v: unknown): v is string =>
  typeof v === "string" && v.trim().length > 0;
const integer = (v: unknown, min: number): v is number =>
  typeof v === "number" && Number.isSafeInteger(v) && v >= min;
const table = (v: unknown) =>
  v === null || (record(v) && integer(v.table, 1) && integer(v.row, 1));
function location(v: unknown): boolean {
  if (!record(v)) return false;
  if (v.kind === "txt")
    return (
      integer(v.start_char, 0) &&
      integer(v.end_char, 1) &&
      v.end_char > v.start_char
    );
  if (v.kind === "pdf") return integer(v.page, 1) && table(v.table);
  if (v.kind === "docx")
    return (
      (v.paragraph === null || integer(v.paragraph, 1)) &&
      Array.isArray(v.section) &&
      v.section.length <= 9 &&
      v.section.every(
        (s: unknown) => typeof s === "string" && s.length <= 200,
      ) &&
      table(v.table)
    );
  return false;
}
function info(
  v: unknown,
  documentId: string,
  runId?: string,
): v is PreviewInfo {
  return (
    record(v) &&
    v.document_id === documentId &&
    id(v.run_id) &&
    (!runId || v.run_id === runId) &&
    (v.format === "txt" || v.format === "pdf" || v.format === "docx") &&
    (v.run_status === "active" || v.run_status === "superseded") &&
    Array.isArray(v.modes) &&
    v.modes.length > 0 &&
    v.modes.every((m: unknown) => m === "text" || m === "pdf_original") &&
    (v.page_count === null || integer(v.page_count, 1)) &&
    integer(v.block_count, 1) &&
    Array.isArray(v.outline) &&
    v.outline.length <= 500 &&
    v.outline.every(
      (h: unknown) =>
        record(h) &&
        id(h.block_id) &&
        typeof h.title === "string" &&
        h.title.length <= 200 &&
        integer(h.level, 1) &&
        h.level <= 9 &&
        location(h.location),
    )
  );
}
function block(v: unknown): v is PreviewBlock {
  return (
    record(v) &&
    id(v.block_id) &&
    integer(v.position, 0) &&
    ["text", "paragraph", "heading", "list_item", "table_row"].includes(
      v.block_type as string,
    ) &&
    typeof v.text === "string" &&
    integer(v.start_char, 0) &&
    integer(v.end_char, 1) &&
    v.end_char > v.start_char &&
    location(v.location)
  );
}
const path = (workspaceId: string, documentId: string) =>
  `/v1/workspaces/${encodeURIComponent(workspaceId)}/documents/${encodeURIComponent(documentId)}/preview`;
export function getPreview(
  workspaceId: string,
  documentId: string,
  runId: string | undefined,
  signal?: AbortSignal,
): Promise<PreviewInfo> {
  const query = new URLSearchParams();
  if (runId !== undefined) query.set("run_id", runId);
  const suffix = query.toString();
  return request(
    path(workspaceId, documentId) + (suffix ? `?${suffix}` : ""),
    { signal },
    (v): v is PreviewInfo => info(v, documentId, runId),
  );
}
export function listPreviewBlocks(
  workspaceId: string,
  documentId: string,
  query: Query,
  signal?: AbortSignal,
): Promise<PreviewBlockPage> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query))
    if (value !== undefined) params.set(key, String(value));
  return request(
    `${path(workspaceId, documentId)}/blocks?${params}`,
    { signal },
    (v): v is PreviewBlockPage =>
      record(v) &&
      v.run_id === query.run_id &&
      Array.isArray(v.items) &&
      v.items.length <= 100 &&
      v.items.every(block) &&
      (v.next_cursor === null || id(v.next_cursor)),
  );
}
