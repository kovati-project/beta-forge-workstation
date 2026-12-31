/**
 * Admin Panel - Authentication & Security Management
 */

import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useInFlight } from '../hooks/useInFlight';
import { useAdminData } from '../hooks/useAdminData';
import { useAdminUsers } from '../hooks/useAdminUsers';
import { useAdminKeys } from '../hooks/useAdminKeys';
import { OverviewSection } from './admin/OverviewSection';
import { UsersSection } from './admin/UsersSection';
import { AppsSection } from './admin/AppsSection';
import { PoliciesSection } from './admin/PoliciesSection';
import { LogsSection } from './admin/LogsSection';
import { KeysSection } from './admin/KeysSection';
import { KeyReveal } from './admin/KeyReveal';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { isAdminOnly } from '../utils/apiErrors';
import { RefreshButton } from './RefreshButton';
import { PageHeader } from './PageHeader';
import { TabList, TabPanel } from './TabList';
import './AdminPanel.css';

// Each tab has its own route (/admin/users, ...), so Settings > Auth can link
// straight to Admin > Users (#288). /admin is the overview.
const ADMIN_TABS = ['overview', 'users', 'apps', 'policies', 'logs', 'keys'];

export function AdminPanel() {
  const { tab: tabParam } = useParams();
  const navigate = useNavigate();
  const tab = ADMIN_TABS.includes(tabParam) ? tabParam : 'overview';
  // A section that a reload replaced with "Unavailable".
  const failed = useDeliveredFailure(tab);
  const setTab = (id) => navigate(id === 'overview' ? '/admin' : `/admin/${id}`);
  const deleting = useInFlight();
  const {
    status, statusReason,
    users, setUsers, usersReason,
    groups, groupsReason,
    apps, appsReason,
    policies, policiesReason,
    logs, logsTotal, logsReason,
    apiKeys, setApiKeys, keysReason, keysStale, reloadKeys,
    loading, reload, refreshing,
  } = useAdminData();
  const [error, setError] = useState(null);

  // Refresh, and the reload after a role change.
  const reloadAndTell = async () => {
    await reload();
    failed.deliver(tab);
  };

  // Called here, above the tabs: form input and a new key outlast a tab change.
  const userActions = useAdminUsers({ users, setUsers, deleting, setError, reloadAndTell });
  const keyActions = useAdminKeys({ setApiKeys, deleting, setError, failed, reloadKeys });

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

  // Not an admin: every read here is refused with the same sentence, and so would
  // every action be. Nothing is broken, so it is said once and in no warning colour.
  const adminOnly = [statusReason, usersReason, groupsReason, appsReason, policiesReason, logsReason, keysReason]
    .find(isAdminOnly);
  // An action refused for that same reason has nothing to add to the note. The note,
  // or "Unavailable", takes the place of the key list: a refused revoke goes above.
  const noKeyList = Boolean(adminOnly || keysReason);
  const said = error || (noKeyList && keyActions.revokeError?.text) || null;
  const banner = adminOnly && said?.includes(adminOnly) ? null : said;

  // Refresh drops a refused revoke that is on screen. On another tab it stays: the
  // tab may have been left before the answer, and it has not been seen then.
  const refresh = () => {
    if (tab === 'keys' || noKeyList) keyActions.setRevokeError(null);
    return reloadAndTell();
  };

  const header = (
    <PageHeader title="Admin & Security" className="admin-header">
      <RefreshButton onClick={refresh} refreshing={refreshing} what="admin data" />
      {banner && <div role="alert" className="error-banner">{banner}</div>}
    </PageHeader>
  );

  if (adminOnly) {
    return (
      <div className="admin-container">
        {header}
        <div className="admin-content">
          <p key={failed.key(tab)} role={failed.role(tab)} className="admin-only">{adminOnly}</p>
          <KeyReveal createdKey={keyActions.createdKey} />
        </div>
      </div>
    );
  }

  return (
    <div className="admin-container">
      {header}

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
        {tab === 'overview' && (
          <OverviewSection
            status={status} statusReason={statusReason}
            users={users} usersReason={usersReason}
            apps={apps} appsReason={appsReason}
            logs={logs} logsTotal={logsTotal} logsReason={logsReason}
            failed={failed}
          />
        )}
        {tab === 'users' && (
          <UsersSection
            users={users} usersReason={usersReason}
            groups={groups} groupsReason={groupsReason}
            failed={failed} deleting={deleting} actions={userActions}
          />
        )}
        {tab === 'apps' && <AppsSection apps={apps} appsReason={appsReason} failed={failed} />}
        {tab === 'policies' && <PoliciesSection policies={policies} policiesReason={policiesReason} failed={failed} />}
        {tab === 'logs' && <LogsSection logs={logs} logsReason={logsReason} failed={failed} />}
        {tab === 'keys' && (
          <KeysSection
            apiKeys={apiKeys} keysReason={keysReason} keysStale={keysStale}
            failed={failed} deleting={deleting} actions={keyActions}
          />
        )}
      </TabPanel>
    </div>
  );
}
