import { useState } from 'react';
import { adminAPI } from '../utils/adminAPI';
import { settle, reasonOf } from '../utils/settle';
import { useRefreshable } from './useRefreshable';

// What the Admin page shows, loaded on mount and on reload().
// Every section loads on its own: one that fails (a 401 with enforcement on, Authentik
// down, no token) shows "unavailable: <reason>" and leaves the others alone.
export function useAdminData() {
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

  return {
    status, statusReason,
    users, setUsers, usersReason,
    groups, groupsReason,
    apps, appsReason,
    policies, policiesReason,
    logs, logsReason,
    apiKeys, setApiKeys, keysReason,
    loading, reload, refreshing,
  };
}
