import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useChatScope } from "./useChatScope";

describe("useChatScope", () => {
  it("restores only the same chat across unmount, and clears explicitly", () => {
    const controller = new AbortController();
    const scope = { type: "documents" as const, document_ids: ["doc"] };
    const first = renderHook(() =>
      useChatScope(controller.signal, "ws", "one"),
    );
    act(() => first.result.current[1](scope));
    first.unmount();
    const other = renderHook(() =>
      useChatScope(controller.signal, "ws", "two"),
    );
    expect(other.result.current[0]).toBeNull();
    other.unmount();
    const restored = renderHook(() =>
      useChatScope(controller.signal, "ws", "one"),
    );
    expect(restored.result.current[0]).toEqual(scope);
    act(() => restored.result.current[1](null));
    restored.unmount();
    const cleared = renderHook(() =>
      useChatScope(controller.signal, "ws", "one"),
    );
    expect(cleared.result.current[0]).toBeNull();
  });

  it("ignores an old setter after switching workspace", () => {
    const controller = new AbortController();
    const hook = renderHook(
      ({ ws }) => useChatScope(controller.signal, ws, "one"),
      { initialProps: { ws: "a" } },
    );
    const oldSetter = hook.result.current[1];
    hook.rerender({ ws: "b" });
    const scope = { type: "documents" as const, document_ids: ["new"] };
    act(() => hook.result.current[1](scope));
    act(() => oldSetter({ type: "documents", document_ids: ["old"] }));
    expect(hook.result.current[0]).toEqual(scope);
  });

  it("clears on workspace change and session abort", () => {
    const controller = new AbortController();
    const scope = { type: "documents" as const, document_ids: ["doc"] };
    const hook = renderHook(
      ({ ws }) => useChatScope(controller.signal, ws, "one"),
      { initialProps: { ws: "a" } },
    );
    act(() => hook.result.current[1](scope));
    hook.rerender({ ws: "b" });
    expect(hook.result.current[0]).toBeNull();
    hook.rerender({ ws: "a" });
    expect(hook.result.current[0]).toBeNull();
    act(() => hook.result.current[1](scope));
    act(() => controller.abort());
    expect(hook.result.current[0]).toBeNull();
    const next = new AbortController();
    const fresh = renderHook(() => useChatScope(next.signal, "a", "one"));
    expect(fresh.result.current[0]).toBeNull();
  });
});
