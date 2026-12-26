import type { components } from "../types/api.gen";

export type Folder = components["schemas"]["Folder"];

export function folderNameError(value: string): string {
  const name = value.trim();
  if (!name || Array.from(name).length > 100)
    return "Название должно содержать от 1 до 100 символов.";
  if (
    Array.from(name).some(
      (char) =>
        char.charCodeAt(0) < 32 ||
        char.charCodeAt(0) === 127 ||
        char === "/" ||
        char === "\\",
    )
  )
    return "Название содержит недопустимый символ.";
  return "";
}

export function buildFolderTree(folders: Folder[]) {
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  const children = new Map<string | null, Folder[]>();
  for (const folder of folders) {
    const siblings = children.get(folder.parent_id) ?? [];
    siblings.push(folder);
    children.set(folder.parent_id, siblings);
  }
  function path(id: string | null): Folder[] {
    const ancestors: Folder[] = [];
    const seen = new Set<string>();
    while (id !== null) {
      const current = byId.get(id);
      if (!current || seen.has(id)) return [];
      seen.add(id);
      ancestors.unshift(current);
      id = current.parent_id;
    }
    return ancestors;
  }
  function destinations(moving: Folder): (Folder | null)[] {
    const subtree = new Set([moving.id]);
    const queue = [moving];
    let height = 1;
    for (const node of queue) {
      height = Math.max(height, node.depth - moving.depth + 1);
      for (const child of children.get(node.id) ?? []) {
        if (subtree.has(child.id)) continue;
        subtree.add(child.id);
        queue.push(child);
      }
    }
    return [
      null,
      ...folders.filter(
        (folder) => !subtree.has(folder.id) && folder.depth + height <= 3,
      ),
    ];
  }
  return { byId, children, path, destinations };
}
