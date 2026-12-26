import { Btn } from '../Btn';
import { Unavailable } from '../Unavailable';
import { CreateUserForm } from './CreateUserForm';
import { UsersTable } from './UsersTable';

export function UsersSection({ users, usersReason, groups, groupsReason, failed, deleting, actions }) {
  const { showCreateUser, toggleCreateUser } = actions;

  return (
    <div className="admin-section">
      <div className="section-header">
        <h2>User Management</h2>
        <Btn variant={showCreateUser ? 'gray' : 'cyan'} onClick={toggleCreateUser}>
          {showCreateUser ? 'Cancel' : '+ Create User'}
        </Btn>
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
