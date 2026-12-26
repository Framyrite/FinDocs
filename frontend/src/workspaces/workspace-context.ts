import { createContext } from "react";
import type { useWorkspace } from "../hooks/useWorkspace";

export type WorkspaceView = ReturnType<typeof useWorkspace>;
export const WorkspaceContext = createContext<WorkspaceView | null>(null);
