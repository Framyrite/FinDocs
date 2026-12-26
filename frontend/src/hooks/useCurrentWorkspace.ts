import { useContext } from "react";
import { WorkspaceContext } from "../workspaces/workspace-context";
import { useWorkspace } from "./useWorkspace";

// В основном Router используем общий запрос границы пространства.
// Отдельный экран в тесте/встраивании также проверяет доступ через API.
export function useCurrentWorkspace(id: string | null, signal: AbortSignal) {
  const inherited = useContext(WorkspaceContext);
  const standalone = useWorkspace(inherited ? null : id, signal);
  return inherited ?? standalone;
}
