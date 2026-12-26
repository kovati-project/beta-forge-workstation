import { useState } from 'react';
import { adminAPI } from '../utils/adminAPI';
import { useDialogs } from './useDialogs';

const EMPTY_USER = { username: '', email: '', password: '', groups: [] };

// Promote and demote: what to ask before changing a user's admin role (#288,
// moved from Settings > Auth with the API behind it).
const ROLE_ACTIONS = {
  promote: {
    run: (pk) => adminAPI.promoteUser(pk),
    ask: (u) => ({ title: `Make ${u.username} an admin?`, message: 'Admins can change every setting and manage users.', confirmLabel: 'Promote' }),
  },
  demote: {
    run: (pk) => adminAPI.demoteUser(pk),
    ask: (u) => ({ title: `Remove admin rights from ${u.username}?`, message: 'They keep their account as a regular user.', confirmLabel: 'Demote' }),
  },
};

// The forms and row actions of Admin > Users. Called by AdminPanel, not by the
// Users section: what was typed stays when another tab is shown.
export function useAdminUsers({ setUsers, deleting, setError, reloadAndTell }) {
  const { confirm } = useDialogs();

  // Create-user form state
  const [showCreateUser, setShowCreateUser] = useState(false);
  const [newUser, setNewUser] = useState(EMPTY_USER);
  const [userFormError, setUserFormError] = useState(null);
  const [userFormBusy, setUserFormBusy] = useState(false);

  // Edit-user form state (one user at a time)
  const [editUser, setEditUser] = useState(null);
  const [editError, setEditError] = useState(null);
  const [editBusy, setEditBusy] = useState(false);

  const handleCreateUser = async (e) => {
    e.preventDefault();
    if (!newUser.username || !newUser.email || !newUser.password) {
      setUserFormError('All fields are required');
      return;
    }
    setUserFormBusy(true);
    setUserFormError(null);
    try {
      const created = await adminAPI.createUser(newUser);
      setUsers(prev => [...prev, created]);
      setNewUser(EMPTY_USER);
      setShowCreateUser(false);
    } catch (err) {
      setUserFormError(err.message);
    } finally {
      setUserFormBusy(false);
    }
  };

  const startEditUser = (user) => {
    setEditError(null);
    setEditUser({
      pk: user.pk,
      email: user.email || '',
      name: user.name || '',
      is_active: user.is_active !== false,
      groups: user.group_names || [],
    });
  };

  const handleUpdateUser = async (e) => {
    e.preventDefault();
    setEditBusy(true);
    setEditError(null);
    try {
      const { pk, ...payload } = editUser;
      if (!payload.name) delete payload.name;  // blank = leave unchanged
      const updated = await adminAPI.updateUser(pk, payload);
      setUsers(prev => prev.map(u => (u.pk === pk ? updated : u)));
      setEditUser(null);
    } catch (err) {
      setEditError(err.message);
    } finally {
      setEditBusy(false);
    }
  };

  const handleDeleteUser = async (userId, username) => {
    if (deleting.isBusy(`user:${userId}`)) return;
    if (!(await confirm({
      title: `Delete user "${username}"?`, message: 'This cannot be undone.',
      confirmLabel: 'Delete', danger: true,
    }))) return;
    await deleting.run(`user:${userId}`, async () => {
      setError(null);
      try {
        await adminAPI.deleteUser(userId);
        setUsers(prev => prev.filter(u => (u.pk || u.id) !== userId));
      } catch (err) {
        setError(`Delete failed: ${err.message}`);
      }
    });
  };

  // Promote / demote one user at a time; the backend refuses to demote the last
  // active admin and says why (409), which is shown in the error banner.
  const handleRoleChange = async (action, user) => {
    const key = `role:${user.pk}`;
    if (deleting.isBusy(key)) return;
    const { run, ask } = ROLE_ACTIONS[action];
    if (!(await confirm(ask(user)))) return;
    await deleting.run(key, async () => {
      try {
        await run(user.pk);
        setError(null);
        // The role comes from Authentik's superuser groups: read the users back.
        await reloadAndTell();
      } catch (err) {
        setError(`Could not ${action} ${user.username}: ${err.message}`);
      }
    });
  };

  return {
    showCreateUser, setShowCreateUser,
    newUser, setNewUser,
    userFormError, setUserFormError,
    userFormBusy,
    handleCreateUser,
    editUser, setEditUser,
    editError, editBusy,
    startEditUser, handleUpdateUser,
    handleDeleteUser, handleRoleChange,
  };
}
