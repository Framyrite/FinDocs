import { useWorkspace } from "./useWorkspace";

// Совместимость с проверками личного пространства Alpha.
export function usePersonalWorkspace(
  workspaceId: string | null,
  sessionSignal: AbortSignal,
) {
  return useWorkspace(workspaceId, sessionSignal, true);
}
