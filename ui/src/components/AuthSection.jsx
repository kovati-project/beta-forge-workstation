import { useState } from 'react';
import { Link } from 'react-router-dom';
import { getAuthStatus } from '../utils/settingsAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import './AuthSection.css';
import { getServiceUrl } from '../utils/serviceRegistry';

// Settings > Auth: the sign-in service only. Users and roles are managed on
// Admin > Users, the one user-management screen (#288).
export function AuthSection() {
  const [authStatus, setAuthStatus] = useState(null);
  const [loading, setLoading] = useState(true);

  // On mount and on Refresh; a late or superseded answer is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const status = await getAuthStatus();
    if (!isCurrent()) return;
    setAuthStatus(status);
    setLoading(false);
  });

  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('auth');
  };

  // Where Authentik is served for this browser, not localhost:9080 on the
  // viewer's own machine (#288).
  const authentikUrl = getServiceUrl('authentik');

  if (loading) {
    return <div className="auth-section loading">Loading auth status...</div>;
  }

  return (
    <div className="auth-section">
      <RefreshButton row onClick={reloadAndTell} refreshing={refreshing} what="auth status" />
      {authStatus?.unavailable ? (
        <Unavailable key={failed.key('auth')} role={failed.role('auth')} what="Authentik status" reason={authStatus.unavailable} />
      ) : (
        <div className="auth-status">
          <span className="label">Authentik SSO</span>
          <span className="status">
            <DotStatus status={authStatus?.running ? 'green' : 'red'} />
            {authStatus?.running ? 'running' : authStatus?.reason ? 'not running' : 'stopped'} :
            {authStatus?.port || '9080'}
            {authentikUrl && (
              <a href={authentikUrl} target="_blank" rel="noopener noreferrer" className="open-link">
                Open ↗
              </a>
            )}
          </span>
        </div>
      )}
      {authStatus?.reason && <p className="auth-reason">{authStatus.reason}</p>}

      <div className="auth-users-link">
        <span className="label">Users</span>
        <span className="users-link-text">
          Users and admin roles are managed in{' '}
          <Link to="/admin/users" className="open-link">Admin › Users</Link>
        </span>
      </div>
    </div>
  );
}
