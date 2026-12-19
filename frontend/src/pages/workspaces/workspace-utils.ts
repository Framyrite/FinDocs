export const roleLabels = {
  owner: "Владелец",
  editor: "Редактор",
  viewer: "Читатель",
} as const;
export const stateLabels = {
  active: "Активное",
  archived: "Архив",
  pending_deletion: "Ожидает удаления",
} as const;
export const displayDate = (value: string) =>
  new Date(value).toLocaleString("ru-RU");
export function workspaceNameError(value: string): string {
  const length = Array.from(value.trim()).length;
  return length < 1 || length > 100
    ? "Название должно содержать от 1 до 100 символов."
    : "";
}
