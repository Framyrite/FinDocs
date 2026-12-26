import type { components, operations } from "../types/api.gen";
import type { Folder } from "../folders/folder-tree";
import { request, requestEmpty } from "./client";

type FolderList =
  operations["listFolders"]["responses"][200]["content"]["application/json"];
type FolderCreate = components["schemas"]["FolderCreate"];
type FolderPatch = components["schemas"]["FolderPatch"];
const path = (id: string) => `/v1/workspaces/${encodeURIComponent(id)}/folders`;
function isFolder(
  value: unknown,
  workspace: string,
  id?: string,
): value is Folder {
  if (!value || typeof value !== "object") return false;
  const item: Record<string, unknown> = { ...value };
  return (
    typeof item.id === "string" &&
    item.id.length > 0 &&
    (!id || item.id === id) &&
    item.workspace_id === workspace &&
    (item.parent_id === null || typeof item.parent_id === "string") &&
    typeof item.name === "string" &&
    typeof item.depth === "number" &&
    Number.isInteger(item.depth) &&
    item.depth >= 1 &&
    item.depth <= 3 &&
    typeof item.document_count === "number" &&
    Number.isInteger(item.document_count) &&
    item.document_count >= 0 &&
    typeof item.version === "number" &&
    Number.isInteger(item.version) &&
    item.version >= 1 &&
    typeof item.created_at === "string" &&
    typeof item.updated_at === "string"
  );
}
export const foldersApi = {
  list(workspace: string, signal?: AbortSignal) {
    return request<FolderList>(
      path(workspace),
      { signal },
      (value): value is FolderList => {
        if (
          !value ||
          typeof value !== "object" ||
          !("items" in value) ||
          !Array.isArray(value.items)
        )
          return false;
        const items = value.items;
        if (
          items.length > 1000 ||
          !items.every((item) => isFolder(item, workspace))
        )
          return false;
        const depths = new Map(items.map((item) => [item.id, item.depth]));
        return (
          depths.size === items.length &&
          items.every((item) =>
            item.parent_id === null
              ? item.depth === 1
              : depths.get(item.parent_id) === item.depth - 1,
          )
        );
      },
    );
  },
  create(workspace: string, data: FolderCreate, signal?: AbortSignal) {
    return request<Folder>(
      path(workspace),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
        signal,
      },
      (value): value is Folder => isFolder(value, workspace),
    );
  },
  update(
    workspace: string,
    id: string,
    data: FolderPatch,
    signal?: AbortSignal,
  ) {
    return request<Folder>(
      `${path(workspace)}/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
        signal,
      },
      (value): value is Folder => isFolder(value, workspace, id),
    );
  },
  remove(workspace: string, id: string, signal?: AbortSignal) {
    return requestEmpty(`${path(workspace)}/${encodeURIComponent(id)}`, {
      method: "DELETE",
      signal,
    });
  },
};
