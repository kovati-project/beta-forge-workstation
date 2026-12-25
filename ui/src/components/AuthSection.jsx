import { useState, useRef } from 'react';
import { getAuthStatus, getAuthUsers, promoteUser, demoteUser, deleteUser } from '../utils/settingsAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import { useDialogs } from '../hooks/useDialogs';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import './AuthSection.css';
import { getServiceUrl } from '../utils/serviceRegistry';

export function AuthSection({ isAppliance }) {
  const [authStatus, setAuthStatus] = useState(null);
  const [users, setUsers] = useState([]);
  const [usersReason, setUsersReason] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(null);
  const busyRef = useRef(false);
  const { confirm, notify } = useDialogs();

  // On mount, on Refresh and after a change; a late or superseded answer is
  // dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const [status, usersData] = await Promise.all([getAuthStatus(), getAuthUsers()]);
    if (!isCurrent()) return;
    setAuthStatus(status);
    setUsers(usersData.users || []);
    setUsersReason(usersData.available === false ? usersData.reason : null);
    setLoading(false);
  });

  // Promote, demote and delete: ask first (naming the user), one change at a
  // time, failures shown on the page (#286).
  const ACTIONS = {
    promote: {
      run: promoteUser,
      ask: (u) => ({ title: `Make ${u.username} an admin?`, message: 'Admins can change every setting and manage users.', confirmLabel: 'Promote' }),
    },
    demote: {
      run: demoteUser,
      ask: (u) => ({ title: `Remove admin rights from ${u.username}?`, message: 'They keep their account as a regular user.', confirmLabel: 'Demote' }),
    },
    delete: {
      run: deleteUser,
      ask: (u) => ({ title: `Delete user ${u.username}?`, message: 'This cannot be undone.', confirmLabel: 'Delete', danger: true }),
    },
  };

  const handleAction = async (action, user) => {
    if (busyRef.current) return;
    const { run, ask } = ACTIONS[action];
    if (!(await confirm(ask(user)))) return;
    busyRef.current = true;
    setBusy(user.id);
    try {
      await run(user.id);
      await reload();
    } catch (err) {
      notify(`Could not ${action} ${user.username}: ${err.message}`, { kind: 'error' });
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  };

  // Where Authentik is served for this browser, not localhost:9080 on the
  // viewer's own machine (#288).
  const authentikUrl = getServiceUrl('authentik');

  if (loading) {
    return <div className="auth-section loading">Loading auth config...</div>;
  }

  return (
    <div className="auth-section">
      <RefreshButton row onClick={reload} refreshing={refreshing} disabled={busy !== null} what="auth status and users" />
      {authStatus?.unavailable ? (
        <Unavailable what="Authentik status" reason={authStatus.unavailable} />
      ) : (
        <div className="auth-status">
          <span className="label">Authentik SSO</span>
          <span className="status">
            <DotStatus status={authStatus?.running ? 'green' : 'red'} />
            {authStatus?.running ? 'running' : 'stopped'} :
            {authStatus?.port || '9080'}
            {authentikUrl && (
              <a href={authentikUrl} target="_blank" rel="noopener noreferrer" className="open-link">
                Open ↗
              </a>
            )}
          </span>
        </div>
      )}

      {authStatus?.forward_auth && (
        <div className="forward-auth">
          <span className="label">Forward Auth</span>
          <span className="services">
            enabled: {authStatus.forward_auth.join(', ')}
          </span>
        </div>
      )}

      <div className="users-section">
        <div className="users-header">
          <span className="header-label">Users</span>
          {!isAppliance && authentikUrl && (
            <a href={authentikUrl} target="_blank" rel="noopener noreferrer" className="add-user-btn">
              + Add User
            </a>
          )}
        </div>

        {usersReason && <Unavailable what="users" reason={usersReason} />}

        <table className="users-table">
          <thead>
            <tr>
              <th>Username</th>
              <th>Email</th>
              <th>Last Login</th>
              <th>Role</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {users.length === 0 ? (
              <tr>
                <td colSpan="5" className="empty">
                  {usersReason ? 'Users unavailable' : 'No users'}
                </td>
              </tr>
            ) : (
              users.map((user) => (
                <tr key={user.id}>
                  <td className="username">{user.username}</td>
                  <td className="email">{user.email}</td>
                  <td className="last-login">{user.last_login || '—'}</td>
                  <td className="role">
                    <span className={`role-badge ${user.role}`}>
                      {user.role}
                    </span>
                  </td>
                  <td className="actions">
                    {!isAppliance && (
                      <div className="action-menu">
                        {user.role === 'user' ? (
                          <button
                            className="action-item promote"
                            onClick={() => handleAction('promote', user)}
                            disabled={busy !== null}
                            title="Promote to admin"
                          >
                            ↑ Promote
                          </button>
                        ) : (
                          <button
                            className="action-item demote"
                            onClick={() => handleAction('demote', user)}
                            disabled={busy !== null}
                            title="Demote to user"
                          >
                            ↓ Demote
                          </button>
                        )}
                        <button
                          className="action-item delete"
                          onClick={() => handleAction('delete', user)}
                          disabled={busy !== null}
                          title="Delete user"
                        >
                          ✕ Delete
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
