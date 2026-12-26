import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import { severityVariant } from '../utils/severity';
import { localTime } from '../utils/localTime';
import './ActiveAlertsList.css';
import './StackedAlerts.css';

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
  // The roles are explicit for the stacked layout on phones (StackedAlerts.css).
  return (
    <table className="active-alerts-table stacked-alerts" role="table">
      <thead role="rowgroup">
        <tr role="row">
          <th role="columnheader">Name</th>
          <th role="columnheader">Severity</th>
          <th role="columnheader">Since</th>
          <th role="columnheader">Instance</th>
          <th role="columnheader">Description</th>
        </tr>
      </thead>
      <tbody role="rowgroup">
        {alerts.active.map((a, i) => (
          <tr role="row" key={`${a.name}-${a.instance}-${a.starts_at}-${i}`}>
            <td role="cell" className="active-alert-name stacked-title">{a.name}</td>
            <td role="cell" className="stacked-badge">
              <Tag variant={severityVariant(a.severity)}>{String(a.severity || 'info').toUpperCase()}</Tag>
            </td>
            <td role="cell" className="active-alert-muted" data-label="Since">
              {localTime(a.starts_at)}
              {/* Alertmanager did not answer: this is what the webhook last recorded. */}
              {a.source === 'history' && (
                <div className="active-alert-unconfirmed">Not confirmed. Last seen {localTime(a.last_seen)}</div>
              )}
            </td>
            <td role="cell" className="active-alert-muted" data-label="Instance">{a.instance || '—'}</td>
            <td role="cell">{a.description || a.summary}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
