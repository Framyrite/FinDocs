// События живут только в памяти вкладки; персональные данные не передаются.
interface WorkspaceInvalidation {
  workspaceId: string;
  accessLost: boolean;
}
const listeners = new Set<(event: WorkspaceInvalidation) => void>();
export function notifyWorkspaceInvalidated(event: WorkspaceInvalidation) {
  for (const listener of listeners) listener(event);
}
export function subscribeWorkspaceInvalidation(
  listener: (event: WorkspaceInvalidation) => void,
) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
