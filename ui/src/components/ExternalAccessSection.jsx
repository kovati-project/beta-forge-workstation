import { useState } from 'react';
import { getNetworkRoutes } from '../utils/exposeAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import { RefreshButton } from './RefreshButton';
import { useRefreshable } from '../hooks/useRefreshable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './ExternalAccessSection.css';

/**
 * What the Caddy reverse proxy is configured to serve, read from Caddy's own
 * config (GET /api/network -> routes). Read-only: every route listed is exposed
 * by definition; to change one, edit the Caddyfile (/data/caddy/Caddyfile).
 */
export function ExternalAccessSection() {
  const [routes, setRoutes] = useState([]);
  const [routesReason, setRoutesReason] = useState(null);
  const [caddyStatus, setCaddyStatus] = useState('unknown');
  const [loading, setLoading] = useState(true);

  // On mount and on Refresh (or Retry). The routes shown stay on screen while
  // it reloads; a late or superseded answer is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const data = await getNetworkRoutes();
    if (!isCurrent()) return;
    setRoutes(data.routes || []);
    setRoutesReason(data.routes_available === false ? (data.routes_reason || 'unavailable') : null);
    setCaddyStatus(data.caddy_status || 'unknown');  // never assume it is running
    setLoading(false);
  });
  const failed = useDeliveredFailure(); // what a Refresh found
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('routes');
  };

  const target = (route) => (route.action === 'redirect'
    ? `redirect to ${route.target}`
    : (route.upstreams || []).join(', ') || '—');

  return (
    <div className="external-access-section">
      {!loading && (
        <RefreshButton
          row
          onClick={reloadAndTell}
          refreshing={refreshing}
          retry={Boolean(routesReason)}
          what="Caddy routes"
        />
      )}
      <div className="caddy-status">
        <span>Caddy reverse proxy:</span>
        <div className="status-indicator">
          <DotStatus status={caddyStatus === 'running' ? 'green' : caddyStatus === 'unknown' ? 'gray' : 'red'} />
          <span>{caddyStatus}</span>
        </div>
      </div>

      {loading ? (
        <div className="loading">Loading routes...</div>
      ) : routesReason ? (
        <Unavailable key={failed.key('routes')} role={failed.role('routes')} what="Caddy routes" reason={routesReason} />
      ) : (
        <table className="routes-table">
          <thead>
            <tr>
              <th>Host</th>
              <th>Path</th>
              <th>Target</th>
              <th>Sign-in</th>
            </tr>
          </thead>
          <tbody>
            {routes.length === 0 ? (
              <tr>
                <td colSpan="4" className="empty">
                  Caddy has no HTTP routes configured
                </td>
              </tr>
            ) : (
              routes.map((route, i) => (
                <tr key={`${(route.hosts || []).join(',')}${route.path}${target(route)}${i}`}>
                  <td className="service-name">{(route.hosts || []).join(', ') || 'any host'}</td>
                  <td className="path">{route.path || 'any path'}</td>
                  <td className="path">{target(route)}</td>
                  <td>{route.auth ? `Authentik (${route.auth})` : 'none'}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      )}
    </div>
  );
}
