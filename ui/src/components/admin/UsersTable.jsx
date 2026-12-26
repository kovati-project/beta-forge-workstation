import { EditUserForm } from './EditUserForm';

// Authentik account types (#607). Delete is offered only for a person's account:
// the API refuses service accounts and accounts whose type it does not know.
const PERSON_TYPES = ['internal', 'external'];
const SERVICE_TYPES = ['service_account', 'internal_service_account'];

/** Label beside the username of an account that is not known to be a person's. */
function AccountBadge({ type }) {
  if (PERSON_TYPES.includes(type)) return null;
  // The space keeps copied and screen-reader text from joining it to the username.
  return (
    <>
      {' '}
      <span className="account-badge">
        {SERVICE_TYPES.includes(type) ? 'service account' : 'unknown type'}
      </span>
    </>
  );
}

export function UsersTable({ users, groups, groupsReason, deleting, actions }) {
  const { editUser, closeEditUser, startEditUser, handleDeleteUser, handleRoleChange } = actions;

  return (
    <div className="users-table user-list">
      <div className="table-header">
        <span className="col-username">Username</span>
        <span className="col-email">Email</span>
        <span className="col-role">Role</span>
        <span className="col-groups">Groups</span>
        <span className="col-created">Created</span>
        <span className="col-last">Last Login</span>
        <span className="col-actions"></span>
      </div>
      {users.map((user) => (
        <div key={user.pk || user.id}>
          <div className="table-row">
            <span className="col-username">
              {user.username || 'N/A'}
              <AccountBadge type={user.type} />
              {user.is_active === false && <>{' '}<span className="account-badge inactive">deactivated</span></>}
            </span>
            <span className="col-email">{user.email || 'N/A'}</span>
            <span className="col-role">
              <span className={`role-badge ${user.is_superuser ? 'admin' : 'user'}`}>
                {user.is_superuser ? 'admin' : 'user'}
              </span>
            </span>
            <span className="col-groups">
              {(user.group_names || []).length === 0
                ? <span className="muted">—</span>
                : user.group_names.map(g => <span key={g} className="group-chip">{g}</span>)}
            </span>
            <span className="col-created">{user.date_joined ? new Date(user.date_joined).toLocaleDateString() : '—'}</span>
            <span className="col-last">{user.last_login ? new Date(user.last_login).toLocaleString() : 'Never'}</span>
            <span className="col-actions">
              <button
                className="btn-secondary-sm"
                onClick={() => (editUser?.pk === user.pk ? closeEditUser() : startEditUser(user))}
                title="Edit user"
              >
                {editUser?.pk === user.pk ? 'Cancel' : 'Edit'}
              </button>
              {user.is_superuser ? (
                <button
                  className="btn-secondary-sm"
                  onClick={() => handleRoleChange('demote', user)}
                  disabled={deleting.isBusy(`role:${user.pk}`)}
                  title="Remove admin rights"
                  aria-label={`Demote ${user.username}`}
                >
                  {deleting.isBusy(`role:${user.pk}`) ? 'Demoting…' : 'Demote'}
                </button>
              ) : (
                <button
                  className="btn-secondary-sm"
                  onClick={() => handleRoleChange('promote', user)}
                  disabled={deleting.isBusy(`role:${user.pk}`)}
                  title="Make admin"
                  aria-label={`Promote ${user.username}`}
                >
                  {deleting.isBusy(`role:${user.pk}`) ? 'Promoting…' : 'Promote'}
                </button>
              )}
              {PERSON_TYPES.includes(user.type) && (
                <button
                  className="btn-danger-sm"
                  onClick={() => handleDeleteUser(user.pk || user.id, user.username)}
                  disabled={deleting.isBusy(`user:${user.pk || user.id}`)}
                  title="Delete user"
                  aria-label={`Delete user ${user.username}`}
                >
                  {deleting.isBusy(`user:${user.pk || user.id}`) ? 'Deleting…' : 'Delete'}
                </button>
              )}
            </span>
          </div>
          {editUser?.pk === user.pk && (
            <EditUserForm user={user} groups={groups} groupsReason={groupsReason} actions={actions} />
          )}
        </div>
      ))}
    </div>
  );
}
