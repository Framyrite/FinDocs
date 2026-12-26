import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { getPreview, listPreviewBlocks } from "./preview";
import { ApiResponseError } from "./errors";
vi.mock("./config", () => ({ API_BASE_URL: "/api", USE_MOCK: false }));
const fetchMock = vi.fn<typeof fetch>();
const reply = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "Content-Type": "application/json" },
  });
const info = {
  document_id: "doc",
  format: "txt",
  run_id: "run",
  run_status: "active",
  modes: ["text"],
  page_count: null,
  block_count: 1,
  outline: [],
};
const item = {
  block_id: "block",
  position: 0,
  block_type: "text",
  text: "hello",
  start_char: 0,
  end_char: 5,
  location: { kind: "txt", start_char: 0, end_char: 5 },
};
beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());
it("requests metadata with encoded IDs, run and signal", async () => {
  fetchMock.mockResolvedValueOnce(reply(info));
  const signal = new AbortController().signal;
  await expect(getPreview("space/a", "doc", "run", signal)).resolves.toEqual(
    info,
  );
  expect(fetchMock.mock.calls[0][0]).toBe(
    "/api/v1/workspaces/space%2Fa/documents/doc/preview?run_id=run",
  );
  expect(fetchMock.mock.calls[0][1]?.signal).toBe(signal);
});
it("loads blocks and encodes cursor", async () => {
  const page = { run_id: "run", items: [item], next_cursor: null };
  fetchMock.mockResolvedValueOnce(reply(page));
  await expect(
    listPreviewBlocks("ws", "doc", { run_id: "run", cursor: "a+b", limit: 50 }),
  ).resolves.toEqual(page);
  expect(String(fetchMock.mock.calls[0][0])).toContain(
    "run_id=run&cursor=a%2Bb&limit=50",
  );
});
it.each([
  { ...info, document_id: "other" },
  { ...info, block_count: 0 },
  { ...info, modes: [] },
])("rejects malformed or mismatched metadata", async (body) => {
  fetchMock.mockResolvedValueOnce(reply(body));
  await expect(getPreview("ws", "doc", undefined)).rejects.toBeInstanceOf(
    ApiResponseError,
  );
});
it.each([
  { run_id: "wrong", items: [item], next_cursor: null },
  {
    run_id: "run",
    items: [{ ...item, location: { kind: "pdf", page: 0, table: null } }],
    next_cursor: null,
  },
])("rejects invalid block pages", async (body) => {
  fetchMock.mockResolvedValueOnce(reply(body));
  await expect(
    listPreviewBlocks("ws", "doc", { run_id: "run" }),
  ).rejects.toBeInstanceOf(ApiResponseError);
});
it("preserves HTTP error codes", async () => {
  fetchMock.mockResolvedValueOnce(
    new Response(
      JSON.stringify({ error: { code: "not_found", message: "Not found" } }),
      { status: 404, headers: { "Content-Type": "application/json" } },
    ),
  );
  await expect(getPreview("ws", "doc", undefined)).rejects.toMatchObject({
    status: 404,
    code: "not_found",
  });
});
