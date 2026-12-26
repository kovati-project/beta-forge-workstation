import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import { severityVariant } from '../utils/severity';
import { localTime } from '../utils/localTime';
import './ActiveAlertsList.css';

// Active alerts in full (the Overview only shows a one-line summary).
export function ActiveAlertsList({ alerts }) {
  const down = alerts?.available === false;
  const seen = useSeen(alerts && !down);
  if (!alerts) return <div className="loading">Loading active alerts...</div>;
  const notice = down && (
    <Unavailable what="active alerts" reason="Could not read /api/alerts (Alertmanager or the API is unreachable)" />
  );
  return (
    <>
      <LiveStatus>{seen && notice}</LiveStatus>
      {down ? !seen && notice : <AlertTable alerts={alerts} />}
    </>
  );
}

function AlertTable({ alerts }) {
  if (alerts.active.length === 0) {
    return <div className="active-alerts-empty">No active alerts</div>;
  }
  return (
    <table className="active-alerts-table">
      <thead>
        <tr>
          <th>Name</th>
          <th>Severity</th>
          <th>Since</th>
          <th>Instance</th>
          <th>Description</th>
        </tr>
      </thead>
      <tbody>
        {alerts.active.map((a, i) => (
          <tr key={`${a.name}-${a.instance}-${a.starts_at}-${i}`}>
            <td className="active-alert-name">{a.name}</td>
            <td><Tag variant={severityVariant(a.severity)}>{String(a.severity || 'info').toUpperCase()}</Tag></td>
            <td className="active-alert-muted">
              {localTime(a.starts_at)}
              {/* Alertmanager did not answer: this is what the webhook last recorded. */}
              {a.source === 'history' && (
                <div className="active-alert-unconfirmed">Not confirmed. Last seen {localTime(a.last_seen)}</div>
              )}
            </td>
            <td className="active-alert-muted">{a.instance || '—'}</td>
            <td>{a.description || a.summary}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
