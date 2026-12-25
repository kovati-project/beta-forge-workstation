import { Panel } from '../../Panel';

export function HelpOperations() {
  const diagnosticChecks = [
    'CPU load within acceptable range',
    'Available RAM above threshold',
    'Disk usage below 90%',
    'All required containers running',
    'GPU temperatures normal',
    'VRAM usage not critically high',
    'Network interfaces reachable',
    'MinIO (S3) accessible',
    'Qdrant accessible',
    'PostgreSQL accessible',
    'Authentik accessible',
    'Caddy reverse proxy healthy',
    'Prometheus scraping endpoints',
    'DCGM exporter active',
    'vLLM endpoints responding',
  ];

  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Operations</h2>
        <p className="help-section-subtitle">
          Operations is the maintenance and diagnostics panel. It provides system health status, per-service restarts, automated diagnostics, a runbook, and maintenance actions — organized across six tabs.
        </p>
      </div>

      <Panel title="Health Tab">
        <div className="help-body">
          <p>A quick-glance summary of overall system state:</p>
          <ul>
            <li><strong>Status indicator</strong> — green (healthy) or red (error). Driven by the diagnostic check results.</li>
            <li><strong>Uptime</strong> — time since the workstation last booted, shown in days, hours, and minutes</li>
            <li><strong>Disk usage gauge</strong> — percentage of total storage consumed</li>
            <li><strong>Last updated</strong> — when the health status was last refreshed</li>
          </ul>
        </div>
      </Panel>

      <Panel title="Services Tab">
        <div className="help-body">
          <p>Lists all running services with per-service restart controls. Use this tab to restart a specific service without cycling it through the Tools page.</p>
          <div className="help-tip">
            <strong>When to restart:</strong> If a service's log shows repeated errors, a crash loop, or if the service is responding slowly and you want to clear its state, a restart is the first remedy to try.
          </div>
          <p style={{marginTop: 8}}>Each card shows the service name, port, and current status. The <strong>Restart</strong> button prompts for confirmation before restarting the Docker container. A database is restarted as it is and never recreated. Another service is recreated, and only when the database or Redis it depends on is running and healthy.</p>
        </div>
      </Panel>

      <Panel title="Diagnostics Tab">
        <div className="help-body">
          <p>Runs 25 automated health checks across the system and shows pass/fail status for each. Run diagnostics when something feels wrong but you don't know where to start.</p>
          <p>Checks include:</p>
          <ul>
            {diagnosticChecks.map((c) => (
              <li key={c}>{c}</li>
            ))}
            <li>…and 10 more network and service-specific checks</li>
          </ul>
          <p>A failing check includes a brief explanation of what failed and how to resolve it. Fix the underlying issue and re-run diagnostics to verify.</p>
        </div>
      </Panel>

      <Panel title="Runbook Tab">
        <div className="help-body">
          <p>A short runbook for this host. The Loadout Manager writes it from <span className="help-code">loadout-manager/profiles.yaml</span> and the compose files, so loadouts, services and ports match what is deployed. It covers:</p>
          <ul>
            <li>Startup sequence</li>
            <li>Loadouts, with their services and GPUs</li>
            <li>Services and their ports</li>
            <li>Common tasks and maintenance</li>
            <li>Troubleshooting, one line per problem</li>
          </ul>
          <p>Step-by-step recovery procedures (a service that does not start, out of memory, a GPU that is not detected, a broken login) are in <span className="help-code">docs/troubleshooting-runbook.md</span> in the repository.</p>
        </div>
      </Panel>

      <Panel title="Maintenance Tab">
        <div className="help-body">
          <p>Action cards for administrative operations:</p>
          <ul>
            <li><strong>System Backup</strong> — starts a full backup (volumes, service data, databases and configs, not model weights) and shows its output on the card.</li>
            <li><strong>Image Update</strong> — pulls the container images and recreates the running services that changed. GPU services and databases are not recreated. OS packages and driver updates run on the host.</li>
            <li><strong>Run Diagnostics</strong> — shortcut to the Diagnostics tab.</li>
            <li><strong>Documentation</strong> — shortcut to the Runbook tab.</li>
          </ul>
          <div className="help-warn">
            <strong>Warning:</strong> Image Update may restart services. Schedule it during low-activity periods. It takes no backup first: run System Backup before you update.
          </div>
        </div>
      </Panel>

      <Panel title="Logs Tab">
        <div className="help-body">
          <p>The newest log lines of one container, with time, level and message. Choose the container under <strong>Service</strong>. For live logs use Monitor → Log Viewer.</p>
        </div>
      </Panel>
    </div>
  );
}
