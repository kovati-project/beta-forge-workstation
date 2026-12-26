// GET /api/admin/status: 'ready', or the 503 detail's authentik value.
const AUTHENTIK_STATES = {
  ready: { label: '● Ready', cls: 'ready' },
  token_not_configured: { label: '● Token not configured', cls: 'error' },
  unreachable: { label: '● Unreachable', cls: 'error' },
  not_ready: { label: '● Not ready', cls: 'error' },
};

export function OverviewSection({
  status, statusReason, users, usersReason, apps, appsReason, logs, logsReason, failed,
}) {
  const authentikState = AUTHENTIK_STATES[status?.authentik]
    || { label: `● ${status?.authentik || 'Unknown'}`, cls: 'error' };

  // A tile a Refresh found unavailable is an alert, read again on a repeat;
  // one there when the page opened is page content.
  const tileKey = (name, reason) => `${name}-${reason ? failed.key('overview') : 0}`;
  const tileRole = (reason) => (reason ? failed.role('overview') : undefined);

  return (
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
          <div className="status-value">{usersReason ? '—' : users.filter((u) => u.is_active !== false).length}</div>
          <p className="status-detail">{usersReason ? `Unavailable: ${usersReason}` : 'Accounts that are not deactivated'}</p>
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
}
