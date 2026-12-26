/**
 * Admin Panel - Authentication & Security Management
 */

import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { adminAPI } from '../utils/adminAPI';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { settle, reasonOf } from '../utils/settle';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { RefreshButton } from './RefreshButton';
import { useRefreshable } from '../hooks/useRefreshable';
import { KEY_SCOPES, keyAccess } from '../utils/keyScopes';
import { PageHeader } from './PageHeader';
import { TabList, TabPanel } from './TabList';
import './AdminPanel.css';

const EMPTY_USER = { username: '', email: '', password: '', groups: [] };

// Each tab has its own route (/admin/users, ...), so Settings > Auth can link
// straight to Admin > Users (#288). /admin is the overview.
const ADMIN_TABS = ['overview', 'users', 'apps', 'policies', 'logs', 'keys'];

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

// GET /api/admin/status: 'ready', or the 503 detail's authentik value.
const AUTHENTIK_STATES = {
  ready: { label: '● Ready', cls: 'ready' },
  token_not_configured: { label: '● Token not configured', cls: 'error' },
  unreachable: { label: '● Unreachable', cls: 'error' },
  not_ready: { label: '● Not ready', cls: 'error' },
};

// Every section loads on its own: one that fails (a 401 with enforcement on, Authentik
// down, no token) shows "unavailable: <reason>" and leaves the others alone.

/** Checkbox list of Authentik groups; `selected` and onChange use group names. */
function GroupPicker({ groups, groupsReason, selected, onChange }) {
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

export function AdminPanel() {
  const { tab: tabParam } = useParams();
  const navigate = useNavigate();
  const tab = ADMIN_TABS.includes(tabParam) ? tabParam : 'overview';
  // A section that a reload replaced with "Unavailable".
  const failed = useDeliveredFailure(tab);
  const setTab = (id) => navigate(id === 'overview' ? '/admin' : `/admin/${id}`);
  const { confirm } = useDialogs();
  const deleting = useInFlight();
  const [status, setStatus] = useState(null);
  const [statusReason, setStatusReason] = useState(null);
  const [users, setUsers] = useState([]);
  const [usersReason, setUsersReason] = useState(null);
  const [groups, setGroups] = useState([]);
  const [groupsReason, setGroupsReason] = useState(null);
  const [apps, setApps] = useState([]);
  const [appsReason, setAppsReason] = useState(null);
  const [policies, setPolicies] = useState(null);
  const [policiesReason, setPoliciesReason] = useState(null);
  const [logs, setLogs] = useState([]);
  const [logsReason, setLogsReason] = useState(null);
  const [apiKeys, setApiKeys] = useState([]);
  const [keysReason, setKeysReason] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  // Create-user form state
  const [showCreateUser, setShowCreateUser] = useState(false);
  const [newUser, setNewUser] = useState(EMPTY_USER);
  const [userFormError, setUserFormError] = useState(null);
  const [userFormBusy, setUserFormBusy] = useState(false);

  // Edit-user form state (one user at a time)
  const [editUser, setEditUser] = useState(null);
  const [editError, setEditError] = useState(null);
  const [editBusy, setEditBusy] = useState(false);

  // Create-key form state
  const [newKeyName, setNewKeyName] = useState('');
  // Least privilege by default; a key without a scope would be an admin key (#269).
  const [newKeyScope, setNewKeyScope] = useState('read-only');
  const [createdKey, setCreatedKey] = useState(null);
  const [keyFormError, setKeyFormError] = useState(null);
  const [keyFormBusy, setKeyFormBusy] = useState(false);
  // An alert, read again on a repeat; coming back to the tab does not repeat it.
  const failKeyForm = (text) => {
    setKeyFormError(text);
    failed.deliver('keyForm');
  };

  // On mount and on Refresh; an answer that arrives after the page was left,
  // or after a newer load started, is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const [st, us, gr, ap, po, lo, ke] = await Promise.all([
      settle(adminAPI.getStatus()),
      settle(adminAPI.listUsers()),
      settle(adminAPI.listGroups()),
      settle(adminAPI.listOAuth2Apps()),
      settle(adminAPI.getSecurityPolicies()),
      settle(adminAPI.getAuthLogs()),
      settle(adminAPI.listKeys()),
    ]);
    if (!isCurrent()) return;

    setStatus(st.value ?? null);
    setStatusReason(st.reason ?? null);
    setUsers(us.value?.users || []);
    setUsersReason(reasonOf(us));
    setGroups(gr.value?.groups || []);
    setGroupsReason(reasonOf(gr));
    setApps(ap.value?.applications || []);
    setAppsReason(reasonOf(ap));
    setPolicies(reasonOf(po) ? null : po.value);
    setPoliciesReason(reasonOf(po));
    setLogs(lo.value?.logs || []);
    setLogsReason(reasonOf(lo));
    setApiKeys(ke.value?.keys || []);
    setKeysReason(reasonOf(ke));
    setLoading(false);
  });

  // Refresh, and the reload after a role change.
  const reloadAndTell = async () => {
    await reload();
    failed.deliver(tab);
  };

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

  const handleGenerateKey = async (e) => {
    e.preventDefault();
    if (!newKeyName.trim()) {
      failKeyForm('Key name is required');
      return;
    }
    setKeyFormBusy(true);
    setKeyFormError(null);
    setCreatedKey(null);
    try {
      const result = await adminAPI.generateKey(newKeyName.trim(), newKeyScope);
      setCreatedKey(result);
      setApiKeys(prev => [...prev, {
        name: result.name, created: result.created, last_used: null,
        prefix: result.key.slice(0, 10) + '...',
        scope: result.scope ?? newKeyScope, access: keyAccess({ ...result, scope: result.scope ?? newKeyScope }),
      }]);
      setNewKeyName('');
    } catch (err) {
      failKeyForm(err.message);
    } finally {
      setKeyFormBusy(false);
    }
  };

  const handleDeleteKey = async (name) => {
    if (deleting.isBusy(`key:${name}`)) return;
    if (!(await confirm({
      title: `Revoke API key "${name}"?`, message: 'Anything using it loses access.',
      confirmLabel: 'Revoke', danger: true,
    }))) return;
    await deleting.run(`key:${name}`, async () => {
      setError(null);
      try {
        await adminAPI.deleteKey(name);
        setApiKeys(prev => prev.filter(k => k.name !== name));
      } catch (err) {
        setError(`Revoke key failed: ${err.message}`);
      }
    });
  };

  const authentikState = AUTHENTIK_STATES[status?.authentik]
    || { label: `● ${status?.authentik || 'Unknown'}`, cls: 'error' };

  // A tile a Refresh found unavailable is an alert, read again on a repeat;
  // one there when the page opened is page content.
  const tileKey = (name, reason) => `${name}-${reason ? failed.key('overview') : 0}`;
  const tileRole = (reason) => (reason ? failed.role('overview') : undefined);

  const renderOverview = () => (
    <div className="admin-section">
      <h2>System Overview</h2>
      
      <div className="status-grid">
        <div className="status-card" key={tileKey('status', statusReason)} role={tileRole(statusReason)}>
          <h3>Authentication Service</h3>
          <div className={`status-indicator ${statusReason ? 'error' : authentikState.cls}`}>
            {statusReason ? '● Unavailable' : authentikState.label}
          </div>
          <p className="status-detail">
            {statusReason || status?.message || status?.url || 'Not configured'}
          </p>
        </div>

        <div className="status-card" key={tileKey('users', usersReason)} role={tileRole(usersReason)}>
          <h3>Active Users</h3>
          <div className="status-value">{usersReason ? '—' : users.length}</div>
          <p className="status-detail">{usersReason ? `Unavailable: ${usersReason}` : 'Registered accounts'}</p>
        </div>

        <div className="status-card" key={tileKey('apps', appsReason)} role={tileRole(appsReason)}>
          <h3>OAuth2 Applications</h3>
          <div className="status-value">{appsReason ? '—' : apps.length}</div>
          <p className="status-detail">{appsReason ? `Unavailable: ${appsReason}` : 'Configured apps'}</p>
        </div>

        <div className="status-card" key={tileKey('logs', logsReason)} role={tileRole(logsReason)}>
          <h3>Recent Auth Events</h3>
          <div className="status-value">{logsReason ? '—' : logs.length}</div>
          <p className="status-detail">{logsReason ? `Unavailable: ${logsReason}` : 'Latest from Authentik'}</p>
        </div>
      </div>

      <div className="quick-links">
        <h3>Quick Access</h3>
        {status?.url ? (
          <a href={`${status.url}/if/admin/`} target="_blank" rel="noopener noreferrer" className="btn-link">
            Open Authentik Admin Panel
          </a>
        ) : (
          <p className="muted">The Authentik URL is not known: its status could not be read.</p>
        )}
        <p className="muted">Configure users, apps, and policies in the web admin interface</p>
      </div>
    </div>
  );

  const renderUsers = () => (
    <div className="admin-section">
      <div className="section-header">
        <h2>User Management</h2>
        <button className="btn-primary" onClick={() => { setShowCreateUser(v => !v); setUserFormError(null); }}>
          {showCreateUser ? 'Cancel' : '+ Create User'}
        </button>
      </div>

      {usersReason && <Unavailable key={failed.key('users')} role={failed.role('users')} what="Authentik users" reason={usersReason} />}

      {showCreateUser && (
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
          <button type="submit" className="btn-primary" disabled={userFormBusy}>
            {userFormBusy ? 'Creating…' : 'Create User'}
          </button>
        </form>
      )}

      {usersReason ? null : users.length === 0 ? (
        <p className="empty">No users configured. Create one above or visit the Authentik admin panel.</p>
      ) : (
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
                    onClick={() => (editUser?.pk === user.pk ? setEditUser(null) : startEditUser(user))}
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
                  <button type="submit" className="btn-primary" disabled={editBusy}>
                    {editBusy ? 'Saving…' : 'Save'}
                  </button>
                </form>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );

  const renderApiKeys = () => (
    <div className="admin-section">
      <h2>API Keys</h2>

      <form className="create-form" onSubmit={handleGenerateKey}>
        <h3>Generate New Key</h3>
        {keyFormError && <div key={failed.key('keyForm')} role={failed.role('keyForm')} className="form-error">{keyFormError}</div>}
        {createdKey && (
          <div className="key-reveal">
            <p>Key generated — copy it now, it will not be shown again:</p>
            <code className="key-value">{createdKey.key}</code>
          </div>
        )}
        <div className="inline-form">
          <input
            type="text" placeholder="Key name (e.g. ci-runner)" aria-label="Key name"
            value={newKeyName} onChange={e => setNewKeyName(e.target.value)}
          />
          <select
            aria-label="Key access" value={newKeyScope}
            onChange={e => setNewKeyScope(e.target.value)}
          >
            {KEY_SCOPES.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          <button type="submit" className="btn-primary" disabled={keyFormBusy}>
            {keyFormBusy ? 'Generating…' : 'Generate'}
          </button>
        </div>
      </form>

      {keysReason ? (
        <Unavailable key={failed.key('keys')} role={failed.role('keys')} what="API keys" reason={keysReason} />
      ) : apiKeys.length === 0 ? (
        <p className="empty">No API keys configured.</p>
      ) : (
        <div className="users-table keys-table">
          <div className="table-header">
            <span className="col-username">Name</span>
            <span className="col-access">Access</span>
            <span className="col-email">Key (prefix)</span>
            <span className="col-created">Created</span>
            <span className="col-last">Last Used</span>
            <span className="col-actions"></span>
          </div>
          {apiKeys.map((k) => (
            <div key={k.name} className="table-row">
              <span className="col-username">{k.name}</span>
              <span className={`col-access access-${keyAccess(k)}`} title={k.scope ? `scope: ${k.scope}` : 'no scope (legacy key): full access'}>
                {keyAccess(k) === 'admin' ? 'Full access' : 'Read-only'}
              </span>
              <span className="col-email"><code>{k.prefix}</code></span>
              <span className="col-created">{k.created || '—'}</span>
              <span className="col-last">{k.last_used || 'Never'}</span>
              <span className="col-actions">
                <button
                  className="btn-danger-sm"
                  onClick={() => handleDeleteKey(k.name)}
                  disabled={deleting.isBusy(`key:${k.name}`)}
                  aria-label={`Revoke API key ${k.name}`}
                >
                  {deleting.isBusy(`key:${k.name}`) ? 'Revoking…' : 'Revoke'}
                </button>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );

  const renderApps = () => (
    <div className="admin-section">
      <h2>OAuth2 Applications</h2>
      
      {appsReason ? (
        <Unavailable key={failed.key('apps')} role={failed.role('apps')} what="OAuth2 applications" reason={appsReason} />
      ) : apps.length === 0 ? (
        <p className="empty">No OAuth2 providers are configured in Authentik.</p>
      ) : (
        <div className="apps-grid">
          {apps.map((app) => (
            <div key={app.client_id} className="app-card">
              <h3>{app.name}</h3>
              {typeof app.enabled === 'boolean' && (
                <div className={`app-status ${app.enabled ? 'enabled' : 'disabled'}`}>
                  {app.enabled ? '✓ Enabled' : '○ Disabled'}
                </div>
              )}
              <div className="app-details">
                <p><strong>Client ID:</strong> {app.client_id}</p>
                <p><strong>Redirect URIs:</strong></p>
                {(app.redirect_uris || []).length === 0 ? (
                  <code>none configured</code>
                ) : (
                  (app.redirect_uris || []).map((uri) => <code key={uri}>{uri}</code>)
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );

  const POLICY_LABELS = {
    require_auth: 'API access requires credentials',
    trusted_proxies: 'Trusted proxies (identity header)',
    identity_header: 'Identity header',
    open_without_credentials: 'Routes open without credentials (everything else is protected)',
    admin_only_prefixes: 'Admin-only route prefixes',
    writes_protected: 'Methods that need credentials',
  };

  // Why require_auth is on (require_auth_source): appliance mode enforces sign-in
  // whatever LOADOUT_REQUIRE_AUTH says (#723).
  const AUTH_SOURCE_TEXT = {
    env: 'LOADOUT_REQUIRE_AUTH',
    appliance: 'appliance mode',
    both: 'LOADOUT_REQUIRE_AUTH and appliance mode',
  };

  const policyValue = (key, value, all) => {
    const why = key === 'require_auth' && value === true && AUTH_SOURCE_TEXT[all.require_auth_source];
    if (why) return `Yes (${why})`;
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    if (Array.isArray(value)) return value.join(', ') || 'none';
    return String(value);
  };

  const renderPolicies = () => (
    <div className="admin-section">
      <h2>Security Policies</h2>

      {policiesReason ? (
        <Unavailable key={failed.key('policies')} role={failed.role('policies')} what="security policies" reason={policiesReason} />
      ) : policies && (
        <>
          <p className="muted">Enforced by loadout-manager: {policies.source}</p>
          <div className="policies-grid">
            {Object.entries(policies.policies || {}).filter(([key]) => key !== 'require_auth_source').map(([key, value]) => (
              <div className="policy-item" key={key}>
                <span className="policy-key">{POLICY_LABELS[key] || key}</span>
                <span className={`policy-value ${value === true ? 'yes' : value === false ? 'no' : ''}`}>
                  {policyValue(key, value, policies.policies)}
                </span>
              </div>
            ))}
          </div>
          {policies.not_reported && <p className="muted">{policies.not_reported}</p>}
        </>
      )}
    </div>
  );

  const renderLogs = () => (
    <div className="admin-section">
      <h2>Authentication Logs</h2>
      
      {logsReason ? (
        <Unavailable key={failed.key('logs')} role={failed.role('logs')} what="authentication logs" reason={logsReason} />
      ) : logs.length === 0 ? (
        <p className="empty">Authentik has no authentication events yet.</p>
      ) : (
        <div className="logs-table">
          <div className="table-header">
            <span className="col-time">Timestamp</span>
            <span className="col-user">User</span>
            <span className="col-event">Event</span>
            <span className="col-ip">IP Address</span>
            <span className="col-app">Application</span>
          </div>
          {logs.slice(0, 20).map((log, idx) => (
            <div key={idx} className={`table-row ${/error|failed/.test(log.event || '') ? 'error' : ''}`}>
              <span className="col-time">{log.timestamp ? new Date(log.timestamp).toLocaleString() : '—'}</span>
              <span className="col-user">{log.user || '—'}</span>
              <span className="col-event">{log.event}</span>
              <span className="col-ip">{log.ip || '—'}</span>
              <span className="col-app">{log.application || '—'}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );

  if (loading) {
    return (
      <div className="admin-container">
        <PageHeader title="Admin & Security" hidden />
        <div className="loading">
          <div className="spinner"></div>
          <p>Loading admin data...</p>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-container">
      <PageHeader title="Admin & Security" className="admin-header">
        <RefreshButton onClick={reloadAndTell} refreshing={refreshing} what="admin data" />
        {error && <div role="alert" className="error-banner">{error}</div>}
      </PageHeader>

      <TabList
        idBase="admin"
        label="Admin sections"
        className="admin-tabs"
        tabClassName="tab"
        active={tab}
        onChange={setTab}
        tabs={[
          { id: 'overview', label: 'Overview' },
          { id: 'users', label: `Users (${usersReason ? '?' : users.length})` },
          { id: 'apps', label: `OAuth2 Apps (${appsReason ? '?' : apps.length})` },
          { id: 'policies', label: 'Security Policies' },
          { id: 'logs', label: 'Auth Logs' },
          { id: 'keys', label: `API Keys (${keysReason ? '?' : apiKeys.length})` },
        ]}
      />

      <TabPanel idBase="admin" id={tab} className="admin-content">
        {tab === 'overview' && renderOverview()}
        {tab === 'users' && renderUsers()}
        {tab === 'apps' && renderApps()}
        {tab === 'policies' && renderPolicies()}
        {tab === 'logs' && renderLogs()}
        {tab === 'keys' && renderApiKeys()}
      </TabPanel>
    </div>
  );
}
