import { Btn } from '../Btn';
import { GroupPicker } from './GroupPicker';

export function CreateUserForm({ groups, groupsReason, actions }) {
  const { newUser, setNewUser, userFormError, userFormBusy, handleCreateUser } = actions;

  return (
    <form className="create-form" onSubmit={handleCreateUser}>
      <h3>New User</h3>
      {userFormError && <div role="alert" className="form-error">{userFormError}</div>}
      <label>Username
        <input
          type="text" value={newUser.username} autoComplete="off"
          onChange={e => setNewUser(v => ({ ...v, username: e.target.value }))}
        />
      </label>
      <label>Email
        <input
          type="email" value={newUser.email}
          onChange={e => setNewUser(v => ({ ...v, email: e.target.value }))}
        />
      </label>
      <label>Password
        <input
          type="password" value={newUser.password} autoComplete="new-password"
          onChange={e => setNewUser(v => ({ ...v, password: e.target.value }))}
        />
      </label>
      <fieldset className="group-fieldset">
        <legend>Groups / roles</legend>
        <GroupPicker
          groups={groups} groupsReason={groupsReason} selected={newUser.groups}
          onChange={sel => setNewUser(v => ({ ...v, groups: sel }))}
        />
      </fieldset>
      <Btn type="submit" variant="cyan" disabled={userFormBusy}>
        {userFormBusy ? 'Creating…' : 'Create User'}
      </Btn>
    </form>
  );
}
