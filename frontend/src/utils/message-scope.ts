import type { MessageScope } from "../types/api-v1";
export function copyScope(scope: MessageScope): MessageScope {
  switch (scope.type) {
    case "workspace":
      return { type: "workspace" };
    case "documents":
      return { type: "documents", document_ids: [...scope.document_ids] };
    case "folders":
      return {
        type: "folders",
        folder_ids: [...scope.folder_ids],
        include_subfolders: scope.include_subfolders,
      };
  }
}
export function sameScope(left: MessageScope, right: MessageScope): boolean {
  if (left.type !== right.type) return false;
  if (left.type === "workspace" || right.type === "workspace") return true;
  if (
    left.type === "folders" &&
    right.type === "folders" &&
    left.include_subfolders !== right.include_subfolders
  )
    return false;
  const a = [
    ...(left.type === "documents" ? left.document_ids : left.folder_ids),
  ].sort();
  const b = [
    ...(right.type === "documents" ? right.document_ids : right.folder_ids),
  ].sort();
  return a.length === b.length && a.every((id, i) => id === b[i]);
}
