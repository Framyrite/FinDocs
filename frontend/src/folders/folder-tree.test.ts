import { expect, it } from "vitest";
import { buildFolderTree, folderNameError } from "./folder-tree";
import type { Folder } from "./folder-tree";
function folder(id: string, parent_id: string | null, depth: number): Folder {
  return {
    id,
    parent_id,
    depth,
    workspace_id: "team",
    name: id,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    version: 1,
    document_count: 0,
  };
}
const a = folder("a", null, 1),
  b = folder("b", "a", 2),
  c = folder("c", "b", 3),
  d = folder("d", null, 1),
  e = folder("e", "d", 2);
const tree = buildFolderTree([a, d, b, e, c]);
it("учитывает высоту всего поддерева при переносе", () => {
  expect(tree.destinations(a)).toEqual([null]);
  expect(tree.destinations(b)).toEqual([null, a, d]);
  expect(tree.destinations(c)).toEqual([null, a, d, b, e]);
});
it("строит путь от корня и безопасно обрабатывает исчезнувшую папку", () => {
  expect(tree.path(c.id)).toEqual([a, b, c]);
  expect(tree.path("missing")).toEqual([]);
  expect(tree.children.get(null)).toEqual([a, d]);
});
it("проверяет Unicode-длину и запрещённые разделители", () => {
  expect(folderNameError("📁".repeat(100))).toBe("");
  for (const invalid of [" ", "a/b", "a\\b", "a\u0001b", "📁".repeat(101)])
    expect(folderNameError(invalid)).not.toBe("");
});
