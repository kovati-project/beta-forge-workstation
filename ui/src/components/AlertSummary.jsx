import { Link } from 'react-router-dom';
import { tabPath } from '../utils/historyChart';
import './AlertSummary.css';

// One line on the Overview: how many alerts are firing, and a way to the Alerts tab.
export function AlertSummary({ alerts }) {
  if (!alerts) return null;                   // first request still running
  if (alerts.available === false) {
    return (
      <div className="alert-summary alert-summary-unknown" role="status">
        Alert status unavailable (could not read /api/alerts)
        <Link to={tabPath('alerts')} className="alert-summary-link">Alerts</Link>
      </div>
    );
  }
  const n = alerts.active.length;
  if (n === 0) {
    return <div className="alert-summary alert-summary-ok" role="status">No active alerts</div>;
  }
  const names = [...new Set(alerts.active.map((a) => a.name).filter(Boolean))];
  return (
    <div className="alert-summary alert-summary-firing" role="status">
      <span className="alert-summary-count">⚠ {n} active {n === 1 ? 'alert' : 'alerts'}</span>
      <span className="alert-summary-names">{names.join(', ')}</span>
      <Link to={tabPath('alerts')} className="alert-summary-link">View alerts</Link>
    </div>
  );
}
