import { useContext, useId } from "react";
import { Link, useNavigate } from "react-router-dom";
import { WorkspaceContext } from "./workspace-context";
import { getPersonalLibraryPath } from "../auth/auth-navigation";

const roles = {
  owner: "Владелец",
  editor: "Редактор",
  viewer: "Читатель",
} as const;
const states = {
  active: "",
  archived: " · Архив",
  pending_deletion: " · Ожидает удаления",
} as const;

export function WorkspaceSwitcher() {
  const view = useContext(WorkspaceContext);
  const navigate = useNavigate();
  const id = useId();
  if (!view || view.workspaces.length === 0) return null;
  const selected = view.workspace;
  return (
    <div className="workspace-switcher">
      <label htmlFor={id} className="visually-hidden">
        Рабочее пространство
      </label>
      <select
        id={id}
        title={selected?.name}
        value={selected?.id ?? ""}
        disabled={view.isLoading}
        onChange={(event) => {
          const next = view.workspaces.find(
            (item) => item.id === event.target.value,
          );
          if (next && next.id !== selected?.id)
            navigate(getPersonalLibraryPath(next.id));
        }}
      >
        {!selected && (
          <option value="" disabled>
            Выберите пространство
          </option>
        )}
        {(["personal", "shared"] as const).map((kind) => (
          <optgroup key={kind} label={kind === "personal" ? "Личное" : "Общие"}>
            {view.workspaces
              .filter((item) => item.kind === kind)
              .map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {roles[item.my_role]}
                  {states[item.status]}
                </option>
              ))}
          </optgroup>
        ))}
      </select>
      <Link to="/workspaces/new">Создать пространство</Link>
      {selected && (
        <span className="workspace-role">
          {roles[selected.my_role]} · Участников: {selected.member_count}
        </span>
      )}
    </div>
  );
}
