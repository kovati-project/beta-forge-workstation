import { useEffect, useRef, useState } from 'react';
import { adminAPI } from '../utils/adminAPI';
import { errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import { useDialogs } from './useDialogs';

const EMPTY_USER = { username: '', email: '', password: '', groups: [] };

// Promote and demote: what to ask before changing a user's admin role (#288,
// moved from Settings > Auth with the API behind it).
const ROLE_ACTIONS = {
  promote: {
    run: (pk) => adminAPI.promoteUser(pk),
    doing: 'promoting',
    ask: (u) => ({ title: `Make ${u.username} an admin?`, message: 'Admins can change every setting and manage users.', confirmLabel: 'Promote' }),
  },
  demote: {
    run: (pk) => adminAPI.demoteUser(pk),
    doing: 'demoting',
    ask: (u) => ({ title: `Remove admin rights from ${u.username}?`, message: 'They keep their account as a regular user.', confirmLabel: 'Demote' }),
  },
};

// The fields that differ from what the form was opened with. The rest is not sent:
// the form may have been filled from a list that was out of date. A blank name
// means "leave it", as the API has no way to clear it here. `unsure` are the fields of
// a save that failed: part of it may be stored, so they are sent whatever they are.
const comparable = (v) => (Array.isArray(v) ? [...v].sort().join('\n') : v);
function fieldsToSend(opened, now, unsure = []) {
  return Object.fromEntries(['email', 'name', 'is_active', 'groups']
    .filter((k) => unsure.includes(k) || comparable(now[k]) !== comparable(opened[k]))
    .filter((k) => k !== 'name' || now.name)
    .map((k) => [k, now[k]]));
}

// Which opening of a form is on screen: null when it is closed, else a new number
// each time. A request keeps the number of the form that sent it, so a late answer
// cannot touch a form opened afterwards. Leaving the page closes the form.
function useFormOpening() {
  const [id, setId] = useState(null);
  const current = useRef(null);
  const last = useRef(0);
  const set = (next) => { current.current = next; setId(next); };
  useEffect(() => () => { current.current = null; }, []);
  return {
    id,
    open: () => { last.current += 1; set(last.current); },
    close: () => set(null),
    isCurrent: (n) => current.current === n,
  };
}

// The forms and row actions of Admin > Users. Called by AdminPanel, not by the
// Users section: what was typed stays when another tab is shown.
export function useAdminUsers({ users, setUsers, deleting, setError, reloadAndTell }) {
  const { confirm, notify, notifyIfGone } = useDialogs();

  // Create-user form state
  const createForm = useFormOpening();
  const [newUser, setNewUser] = useState(EMPTY_USER);
  const [userFormError, setUserFormError] = useState(null);
  const [creatingForm, setCreatingForm] = useState(null); // the form being sent
  const sentForms = useRef(new Set()); // create forms with a request not answered yet

  // Edit-user form state (one user at a time)
  const editForm = useFormOpening();
  const [editUser, setEditUser] = useState(null);
  const [openedUser, setOpenedUser] = useState(null); // editUser as it was when opened
  const [editError, setEditError] = useState(null);
  const [savingForm, setSavingForm] = useState(null); // the form being sent
  const savingUsers = useRef(new Set()); // pks with a save not answered yet
  const unsureFields = useRef(new Map()); // pk -> fields of its last save, when that failed

  // Cancel drops what was typed, the password with it.
  const closeCreateUser = () => {
    createForm.close();
    setNewUser(EMPTY_USER);
    setUserFormError(null);
  };

  const toggleCreateUser = () => {
    if (createForm.id !== null) return closeCreateUser();
    createForm.open();
    setUserFormError(null);
  };

  const handleCreateUser = async (e) => {
    e.preventDefault();
    if (!newUser.username || !newUser.email || !newUser.password) {
      setUserFormError('All fields are required');
      return;
    }
    const form = createForm.id;
    if (sentForms.current.has(form)) return;
    sentForms.current.add(form);
    const { username } = newUser;
    setCreatingForm(form);
    setUserFormError(null);
    try {
      const created = await adminAPI.createUser(newUser);
      setUsers(prev => [...prev, created]);
      if (createForm.isCurrent(form)) closeCreateUser();
      else notify(`User ${username} was created.`);
    } catch (err) {
      // No answer: the user may exist; the list read again says.
      const unknown = noAnswer(err);
      const said = errorNotice(`creating user ${username}`, err, `Could not create user ${username}`);
      if (createForm.isCurrent(form)) setUserFormError(unknown ? said : err.message);
      else notify(said, { kind: noticeKind(err) });
      if (unknown) await reloadAndTell();
    } finally {
      sentForms.current.delete(form);
      setCreatingForm(cur => (cur === form ? null : cur));
    }
  };

  const closeEditUser = () => {
    editForm.close();
    setEditUser(null);
  };

  // The row still holds the old values while a save runs. A form filled from it now
  // would send them all again and undo that save.
  const startEditUser = (user) => {
    if (savingUsers.current.has(user.pk)) {
      notify(`${user.username} is still being saved. Try again in a moment.`, { kind: 'warning' });
      return;
    }
    editForm.open();
    setEditError(null);
    const values = {
      pk: user.pk,
      email: user.email || '',
      name: user.name || '',
      is_active: user.is_active !== false,
      groups: user.group_names || [],
    };
    setOpenedUser(values);
    setEditUser(values);
  };

  const handleUpdateUser = async (e) => {
    e.preventDefault();
    const form = editForm.id;
    const { pk } = editUser;
    if (savingUsers.current.has(pk)) return;
    const username = users.find(u => u.pk === pk)?.username;
    const payload = fieldsToSend(openedUser, editUser, unsureFields.current.get(pk));
    if (Object.keys(payload).length === 0) {
      notify(`Nothing to save for ${username}.`);
      return closeEditUser();
    }
    setSavingForm(form);
    savingUsers.current.add(pk);
    setEditError(null);
    try {
      const updated = await adminAPI.updateUser(pk, payload);
      unsureFields.current.delete(pk);
      setUsers(prev => prev.map(u => (u.pk === pk ? updated : u)));
      if (editForm.isCurrent(form)) closeEditUser();
    } catch (err) {
      unsureFields.current.set(pk, Object.keys(payload));
      // Not known whether it was saved: an amber notice, which stays when the
      // reload below cannot read the users and takes the form away.
      if (noAnswer(err)) notify(errorNotice(`saving user ${username}`, err), { kind: 'warning' });
      else if (editForm.isCurrent(form)) setEditError(err.message);
      else notify(`Could not save user ${username}: ${err.message}`, { kind: 'error' });
      // Part of it was, or may have been, stored: read the users back, or the form
      // opened again shows the old values and its next save would undo it.
      if (err.partlySaved || noAnswer(err)) await reloadAndTell();
    } finally {
      savingUsers.current.delete(pk);
      setSavingForm(cur => (cur === form ? null : cur));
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
        const said = errorNotice(`deleting user ${username}`, err);
        if (noAnswer(err)) {
          notify(said, { kind: 'warning' });
          await reloadAndTell();
        } else {
          setError(`Delete failed: ${err.message}`);
          notifyIfGone(said, { kind: 'error' });
        }
      }
    });
  };

  // Promote / demote one user at a time; the backend refuses to demote the last
  // active admin and says why (409), which is shown in the error banner.
  const handleRoleChange = async (action, user) => {
    const key = `role:${user.pk}`;
    if (deleting.isBusy(key)) return;
    const { run, ask, doing } = ROLE_ACTIONS[action];
    if (!(await confirm(ask(user)))) return;
    await deleting.run(key, async () => {
      try {
        await run(user.pk);
        setError(null);
        // The role comes from Authentik's superuser groups: read the users back.
        await reloadAndTell();
      } catch (err) {
        const said = errorNotice(`${doing} ${user.username}`, err);
        if (noAnswer(err)) {
          notify(said, { kind: 'warning' });
          await reloadAndTell();
        } else {
          setError(`Could not ${action} ${user.username}: ${err.message}`);
          notifyIfGone(said, { kind: 'error' });
        }
      }
    });
  };

  return {
    showCreateUser: createForm.id !== null,
    toggleCreateUser,
    newUser, setNewUser,
    userFormError,
    userFormBusy: creatingForm !== null && creatingForm === createForm.id,
    handleCreateUser,
    editUser, setEditUser, closeEditUser,
    editError,
    editBusy: savingForm !== null && savingForm === editForm.id,
    startEditUser, handleUpdateUser,
    handleDeleteUser, handleRoleChange,
  };
}
