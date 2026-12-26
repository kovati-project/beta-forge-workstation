import { Unavailable } from '../Unavailable';

export function AppsSection({ apps, appsReason, failed }) {
  return (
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
}
