import { Unavailable } from './Unavailable';
import './ContainerHealthSection.css';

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
      <table className="containers-table">
        <thead>
          <tr>
            <th>Service</th>
            <th>Restarts</th>
            <th>Memory</th>
            <th>CPU</th>
            <th>OOM</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan="5" className="empty">
                No containers
              </td>
            </tr>
          ) : (
            rows.map((container) => {
              const rowClass =
                container.restarts >= 3 || container.oom_killed ? 'alert' : '';
              const oomClass = container.oom_killed ? 'oom-alert' : '';

              return (
                <tr key={container.name} className={rowClass}>
                  <td className="service-name">{container.name}</td>
                  <td>{dash(container.restarts)}</td>
                  <td>{container.memory_mb} MiB</td>
                  <td>{dash(container.cpu_percent, '%')}</td>
                  <td className={oomClass}>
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
