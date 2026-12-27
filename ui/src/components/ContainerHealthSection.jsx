import { Unavailable } from './Unavailable';
import './ContainerHealthSection.css';
import './StackedAlerts.css';

// A value the API could not read is null: show a dash, not a made-up 0 / "no".
const dash = (v, suffix = '') => (v === null || v === undefined ? '—' : `${v}${suffix}`);

// `containers` is the /api/metrics/containers answer ({available, containers, reason}),
// polled by the page; null while the first request is running.
export function ContainerHealthSection({ containers }) {
  if (!containers) {
    return <div className="loading">Loading container metrics...</div>;
  }
  if (containers.available === false) {
    return <Unavailable what="container metrics" reason={containers.reason} />;
  }
  const rows = containers.containers || [];

  return (
    <div className="container-health-section">
      <table className="containers-table stacked-alerts" role="table">
        <thead role="rowgroup">
          <tr role="row">
            <th role="columnheader">Service</th>
            <th role="columnheader">Restarts</th>
            <th role="columnheader">Memory</th>
            <th role="columnheader">CPU</th>
            <th role="columnheader">OOM</th>
          </tr>
        </thead>
        <tbody role="rowgroup">
          {rows.length === 0 ? (
            <tr role="row">
              <td role="cell" colSpan="5" className="empty">
                No containers
              </td>
            </tr>
          ) : (
            rows.map((container) => {
              const rowClass =
                container.restarts >= 3 || container.oom_killed ? 'alert' : '';
              const oomClass = container.oom_killed ? 'oom-alert' : '';

              return (
                <tr role="row" key={container.name} className={rowClass}>
                  <td role="cell" className="service-name stacked-title">{container.name}</td>
                  <td role="cell" data-label="Restarts">{dash(container.restarts)}</td>
                  <td role="cell" data-label="Memory">{container.memory_mb} MiB</td>
                  <td role="cell" data-label="CPU">{dash(container.cpu_percent, '%')}</td>
                  <td role="cell" className={oomClass} data-label="OOM">
                    {container.oom_killed === null || container.oom_killed === undefined
                      ? '—'
                      : container.oom_killed
                        ? 'yes ⚠'
                        : 'no'}
                  </td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}
