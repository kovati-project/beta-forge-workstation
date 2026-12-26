import { Unavailable } from '../Unavailable';

export function LogsSection({ logs, logsReason, failed }) {
  return (
    <div className="admin-section">
      <h2>Authentication Logs</h2>

      {logsReason ? (
        <Unavailable key={failed.key('logs')} role={failed.role('logs')} what="authentication logs" reason={logsReason} />
      ) : logs.length === 0 ? (
        <p className="empty">Authentik has no authentication events yet.</p>
      ) : (
        <div className="logs-table">
          <div className="table-header">
            <span className="col-time">Timestamp</span>
            <span className="col-user">User</span>
            <span className="col-event">Event</span>
            <span className="col-ip">IP Address</span>
            <span className="col-app">Application</span>
          </div>
          {logs.slice(0, 20).map((log, idx) => (
            <div key={idx} className={`table-row ${/error|failed/.test(log.event || '') ? 'error' : ''}`}>
              <span className="col-time">{log.timestamp ? new Date(log.timestamp).toLocaleString() : '—'}</span>
              <span className="col-user" data-label="User">{log.user || '—'}</span>
              <span className="col-event" data-label="Event">{log.event}</span>
              <span className="col-ip" data-label="IP Address">{log.ip || '—'}</span>
              <span className="col-app" data-label="Application">{log.application || '—'}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
