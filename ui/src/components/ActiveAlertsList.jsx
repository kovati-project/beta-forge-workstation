import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import './ActiveAlertsList.css';

const severityVariant = (s) => {
  switch (String(s || '').toLowerCase()) {
    case 'critical': return 'red';
    case 'warning': return 'amber';
    case 'info': return 'cyan';
    default: return 'gray';
  }
};

// Active alerts in full (the Overview only shows a one-line summary).
export function ActiveAlertsList({ alerts }) {
  if (!alerts) return <div className="loading">Loading active alerts...</div>;
  if (alerts.available === false) {
    return <Unavailable what="active alerts" reason="Could not read /api/alerts (Alertmanager or the API is unreachable)" />;
  }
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
            <td className="active-alert-muted">{a.starts_at || '—'}</td>
            <td className="active-alert-muted">{a.instance || '—'}</td>
            <td>{a.description || a.summary}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
