import { Btn } from '../Btn';
import { GroupPicker } from './GroupPicker';

export function EditUserForm({ user, groups, groupsReason, actions }) {
  const { editUser, setEditUser, editError, editBusy, handleUpdateUser } = actions;

  return (
    <form className="create-form edit-user-form" onSubmit={handleUpdateUser}>
      <h3>Edit {user.username}</h3>
      {editError && <div role="alert" className="form-error">{editError}</div>}
      <label>Email
        <input
          type="email" value={editUser.email}
          onChange={e => setEditUser(v => ({ ...v, email: e.target.value }))}
        />
      </label>
      <label>Name
        <input
          type="text" value={editUser.name}
          onChange={e => setEditUser(v => ({ ...v, name: e.target.value }))}
        />
      </label>
      <label className="group-option">
        <input
          type="checkbox" checked={editUser.is_active}
          onChange={e => setEditUser(v => ({ ...v, is_active: e.target.checked }))}
        />
        Active
      </label>
      <fieldset className="group-fieldset">
        <legend>Groups / roles</legend>
        <GroupPicker
          groups={groups} groupsReason={groupsReason} selected={editUser.groups}
          onChange={sel => setEditUser(v => ({ ...v, groups: sel }))}
        />
      </fieldset>
      <Btn type="submit" variant="cyan" disabled={editBusy}>
        {editBusy ? 'Saving…' : 'Save'}
      </Btn>
    </form>
  );
}
