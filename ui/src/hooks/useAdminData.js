import { useRef, useState } from 'react';
import { adminAPI } from '../utils/adminAPI';
import { settle, reasonOf } from '../utils/settle';
import { POLL_TIMEOUT_MS, startDeadline } from '../utils/poll';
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
  const [logsTotal, setLogsTotal] = useState(null);
  const [apiKeys, setApiKeys] = useState([]);
  const [keysReason, setKeysReason] = useState(null);
  const [keysStale, setKeysStale] = useState(null);
  const keyReads = useRef(0); // the newest read of the key list wins
  const [loading, setLoading] = useState(true);

  // On mount and on Refresh; an answer that arrives after the page was left,
  // or after a newer load started, is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const keyReadsBefore = keyReads.current;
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
    setLogsTotal(lo.value?.total ?? null);
    // Not the keys when reloadKeys() started meanwhile: what it reads is newer.
    if (keyReads.current === keyReadsBefore) {
      keyReads.current += 1; // and one still under way is older than these
      setApiKeys(ke.value?.keys || []);
      setKeysReason(reasonOf(ke));
      setKeysStale(null);
    }
    setLoading(false);
  });

  // The key list alone, after a generate or revoke that got no answer. It has a
  // deadline; when it fails the old rows stay and `keysStale` says why. Resolves
  // false then.
  const reloadKeys = async () => {
    keyReads.current += 1;
    const read = keyReads.current;
    const request = new AbortController();
    const callOff = startDeadline(request, POLL_TIMEOUT_MS);
    try {
      const data = await adminAPI.listKeys({ signal: request.signal });
      if (read !== keyReads.current) return true;
      setApiKeys(data.keys || []);
      setKeysReason(null);
      setKeysStale(null);
      return true;
    } catch (err) {
      if (read !== keyReads.current) return true;
      setKeysStale(err.message);
      return false;
    } finally {
      callOff();
    }
  };

  return {
    status, statusReason,
    users, setUsers, usersReason,
    groups, groupsReason,
    apps, appsReason,
    policies, policiesReason,
    logs, logsTotal, logsReason,
    apiKeys, setApiKeys, keysReason, keysStale, reloadKeys,
    loading, reload, refreshing,
  };
}
