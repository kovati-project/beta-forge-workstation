import { Btn } from '../Btn';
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
            <span className="col-email" data-label="Email">{user.email || 'N/A'}</span>
            <span className="col-role" data-label="Role">
              <span className={`role-badge ${user.is_superuser ? 'admin' : 'user'}`}>
                {user.is_superuser ? 'admin' : 'user'}
              </span>
            </span>
            <span className="col-groups" data-label="Groups">
              {(user.group_names || []).length === 0
                ? <span className="muted">—</span>
                : user.group_names.map(g => <span key={g} className="group-chip">{g}</span>)}
            </span>
            <span className="col-created" data-label="Created">{user.date_joined ? new Date(user.date_joined).toLocaleDateString() : '—'}</span>
            <span className="col-last" data-label="Last Login">{user.last_login ? new Date(user.last_login).toLocaleString() : 'Never'}</span>
            <span className="col-actions">
              <Btn
                size="sm"
                onClick={() => (editUser?.pk === user.pk ? closeEditUser() : startEditUser(user))}
                title="Edit user"
                aria-label={`${editUser?.pk === user.pk ? 'Cancel editing' : 'Edit user'} ${user.username}`}
              >
                {editUser?.pk === user.pk ? 'Cancel' : 'Edit'}
              </Btn>
              {user.is_superuser ? (
                <Btn
                  size="sm"
                  onClick={() => handleRoleChange('demote', user)}
                  busy={deleting.isBusy(`role:${user.pk}`)}
                  title="Remove admin rights"
                  aria-label={`Demote ${user.username}`}
                >
                  {deleting.isBusy(`role:${user.pk}`) ? 'Demoting…' : 'Demote'}
                </Btn>
              ) : (
                <Btn
                  size="sm"
                  onClick={() => handleRoleChange('promote', user)}
                  busy={deleting.isBusy(`role:${user.pk}`)}
                  title="Make admin"
                  aria-label={`Promote ${user.username}`}
                >
                  {deleting.isBusy(`role:${user.pk}`) ? 'Promoting…' : 'Promote'}
                </Btn>
              )}
              {PERSON_TYPES.includes(user.type) && (
                <Btn
                  variant="red"
                  size="sm"
                  onClick={() => handleDeleteUser(user.pk || user.id, user.username)}
                  busy={deleting.isBusy(`user:${user.pk || user.id}`)}
                  title="Delete user"
                  aria-label={`Delete user ${user.username}`}
                >
                  {deleting.isBusy(`user:${user.pk || user.id}`) ? 'Deleting…' : 'Delete'}
                </Btn>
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
