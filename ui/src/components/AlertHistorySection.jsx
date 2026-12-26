import { useState } from 'react';
import { getAlertHistory } from '../utils/monitorAPI';
import { severityVariant } from '../utils/severity';
import { localTime } from '../utils/localTime';
import { usePoll } from '../hooks/usePoll';
import { useSeen } from '../hooks/useSeen';
import { LiveStatus } from './LiveStatus';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import './AlertHistorySection.css';

export const ALERT_HISTORY_POLL_MS = 30000;

const formatDuration = (seconds) => {
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  return `${Math.floor(seconds / 3600)}h`;
};

// GET /api/alerts/history: a firing alert has duration null, a resolved one the
// seconds it lasted, which can be 0. One still firing has lasted from fired_at
// until the list was read.
const durationText = (alert, readAt) => {
  if (alert.status === 'firing') {
    const seconds = Math.round((readAt - new Date(alert.fired_at)) / 1000);
    return Number.isNaN(seconds) ? 'firing' : `firing (${formatDuration(Math.max(0, seconds))})`;
  }
  return typeof alert.duration === 'number' ? formatDuration(alert.duration) : '—';
};

export function AlertHistorySection() {
  // The last list that could be read, and when (reading the clock during render
  // would make the render impure, #288). A failed refresh leaves it on screen.
  const [list, setList] = useState(null); // { alerts, readAt }
  const [error, setError] = useState(null);
  const seen = useSeen(list !== null);

  usePoll(async ({ active, signal }) => {
    const data = await getAlertHistory({ signal });
    if (!active()) return;
    if (!data.error) setList({ alerts: data.alerts || [], readAt: Date.now() });
    setError(data.error || null);
  }, ALERT_HISTORY_POLL_MS);

  if (list === null && error === null) {
    return <div className="loading">Loading alert history...</div>;
  }

  const notice = error && (
    <Unavailable
      what="alert history"
      reason={list ? `${error}. Showing the list read at ${new Date(list.readAt).toLocaleTimeString()}.` : error}
    />
  );

  return (
    <>
      <LiveStatus>{seen && notice}</LiveStatus>
      {!seen && notice}
      {list && <HistoryTable alerts={list.alerts} readAt={list.readAt} />}
    </>
  );
}

function HistoryTable({ alerts, readAt }) {
  return (
    <div className="alert-history-section">
      <table className="alerts-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Severity</th>
            <th>Fired</th>
            <th>Duration</th>
            <th>Description</th>
          </tr>
        </thead>
        <tbody>
          {alerts.length === 0 ? (
            <tr>
              <td colSpan="5" className="empty">
                No alerts (last 7 days)
              </td>
            </tr>
          ) : (
            alerts.map((alert, idx) => (
              <tr key={alert.id ?? idx}>
                <td className="alert-name">{alert.name}</td>
                <td>
                  <Tag variant={severityVariant(alert.severity)}>{alert.severity?.toUpperCase()}</Tag>
                </td>
                <td className="timestamp">{localTime(alert.fired_at)}</td>
                <td className="duration">
                  {durationText(alert, readAt)}
                  {/* A missed "resolved" leaves a record firing; this says how old the news is. */}
                  {alert.status === 'firing' && (
                    <div className="last-seen">Last seen {localTime(alert.last_seen)}</div>
                  )}
                </td>
                <td className="description">{alert.description}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
