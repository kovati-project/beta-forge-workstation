import { Unavailable } from '../Unavailable';

/** Checkbox list of Authentik groups; `selected` and onChange use group names. */
export function GroupPicker({ groups, groupsReason, selected, onChange }) {
  if (groupsReason) {
    return <Unavailable what="Authentik groups" reason={groupsReason} />;
  }
  if (groups.length === 0) {
    return <p className="muted">No Authentik groups available.</p>;
  }
  const toggle = (name) => onChange(
    selected.includes(name) ? selected.filter(g => g !== name) : [...selected, name]
  );
  return (
    <div className="group-picker">
      {groups.map(g => (
        <label key={g.pk} className="group-option">
          <input type="checkbox" checked={selected.includes(g.name)} onChange={() => toggle(g.name)} />
          {g.name}
        </label>
      ))}
    </div>
  );
}
