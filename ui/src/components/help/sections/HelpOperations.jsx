import { Panel } from '../../Panel';

export function HelpOperations() {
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
            <li><strong>Status indicator</strong> — Healthy when Docker answers and the data disk is less than 90% full; Degraded when one of those fails, and Unknown when the disk cannot be read. The reasons are listed under it.</li>
            <li><strong>Uptime</strong> — time since the workstation last booted, in days and hours</li>
            <li><strong>Storage</strong> — GB used of the data disk&apos;s total, with a bar and the percentage</li>
            <li><strong>Last Updated</strong> — when the health status was last refreshed</li>
          </ul>
        </div>
      </Panel>

      <Panel title="Services Tab">
        <div className="help-body">
          <p>Lists every service the compose files define, with its status and a restart control. A stopped service, or one that keeps restarting, can be restarted too. GPU services (run by loadouts), the Loadout Manager itself, an opted-out service and a service that was never deployed cannot, and neither can a stopped log-only service or a finished one-time setup step; the card says why. Use this tab to restart a specific service without cycling it through the Tools page.</p>
          <div className="help-tip">
            <strong>When to restart:</strong> If a service's log shows repeated errors, a crash loop, or if the service is responding slowly and you want to clear its state, a restart is the first remedy to try.
          </div>
          <p style={{marginTop: 8}}>Each card shows the service name, port, and current status. The <strong>Restart</strong> button prompts for confirmation before restarting the Docker container. A database is restarted as it is and never recreated. Another service is recreated, and only when the database or Redis it depends on is running and healthy.</p>
        </div>
      </Panel>

      <Panel title="Diagnostics Tab">
        <div className="help-body">
          <p>Runs three checks and shows pass, fail or unknown for each:</p>
          <ul>
            <li>GPU memory: the GPUs can be read</li>
            <li>Docker daemon: it answers</li>
            <li>Storage capacity: the data disk is less than 90% full</li>
          </ul>
          <p>Each line says what was measured, or why it failed. For the services, databases and backups, run <span className="help-code">bash scripts/healthcheck.sh</span> on the host.</p>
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
          <p>Step-by-step recovery procedures (a service that does not start, out of memory, an NVLink fault, a broken login) are in <span className="help-code">docs/troubleshooting-runbook.md</span> in the repository.</p>
        </div>
      </Panel>

      <Panel title="Maintenance Tab">
        <div className="help-body">
          <p>Action cards for administrative operations:</p>
          <ul>
            <li><strong>System Backup</strong> — <strong>Start Backup</strong> starts a full backup to <span className="help-code">/data/backups</span> (volumes, service data, databases and configs, not model weights) and shows its output on the card.</li>
            <li><strong>Image Update</strong> — <strong>Update Images</strong> pulls the container images and recreates the running services that changed, after you confirm. GPU services and databases are not recreated; a database with a new image or a changed definition is listed under <strong>manual update needed</strong>, with what to run on the host. OS packages and driver updates run on the host: <span className="help-code">bash scripts/update-system.sh</span>. The update runs on the server, one at a time, and it can no longer be stopped from the page: closing or reloading the page does not end it. Until it ends, switching or stopping the loadout is refused, and so are a rollback and a secret rotation. A pull that prints nothing for an hour is stopped and counted as failed. This card and <strong>Settings</strong> &gt; <strong>Stack Management</strong> show the update while it runs, and its result afterwards, also in another tab. Restarting loadout-manager ends the update and loses its result. Images already pulled stay on the host, services already recreated run the new image and the others the old one; a service that was being recreated may be left stopped or missing, and its previous image may not have been recorded for a rollback. Check the services, start what is down and run the update again.</li>
            <li><strong>Diagnostics</strong> — <strong>Run Diagnostics</strong> runs the checks again and opens the Diagnostics tab.</li>
            <li><strong>Documentation</strong> — <strong>Open Runbook</strong> opens the Runbook tab.</li>
          </ul>
          <p>The <strong>manual update needed</strong> list of an image update stays, also after you reload the page, until you dismiss it in that tab or a later update replaces it. loadout-manager keeps it only until it restarts.</p>
          <div className="help-warn">
            <strong>Warning:</strong> Image Update may restart services. Schedule it during low-activity periods. It takes no backup first: run System Backup before you update.
          </div>
        </div>
      </Panel>

      <Panel title="Logs Tab">
        <div className="help-body">
          <p>The newest log lines of one container, with time, level and message. Choose the container under <strong>Service</strong>. For live logs use Monitor → Logs.</p>
        </div>
      </Panel>
    </div>
  );
}
