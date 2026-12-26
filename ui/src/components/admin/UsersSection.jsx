import { Unavailable } from '../Unavailable';
import { CreateUserForm } from './CreateUserForm';
import { UsersTable } from './UsersTable';

export function UsersSection({ users, usersReason, groups, groupsReason, failed, deleting, actions }) {
  const { showCreateUser, setShowCreateUser, setUserFormError } = actions;

  return (
    <div className="admin-section">
      <div className="section-header">
        <h2>User Management</h2>
        <button className="btn-primary" onClick={() => { setShowCreateUser(v => !v); setUserFormError(null); }}>
          {showCreateUser ? 'Cancel' : '+ Create User'}
        </button>
      </div>

      {usersReason && <Unavailable key={failed.key('users')} role={failed.role('users')} what="Authentik users" reason={usersReason} />}

      {showCreateUser && (
        <CreateUserForm groups={groups} groupsReason={groupsReason} actions={actions} />
      )}

      {usersReason ? null : users.length === 0 ? (
        <p className="empty">No users configured. Create one above or visit the Authentik admin panel.</p>
      ) : (
        <UsersTable
          users={users} groups={groups} groupsReason={groupsReason}
          deleting={deleting} actions={actions}
        />
      )}
    </div>
  );
}
