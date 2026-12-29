import { Panel } from '../../Panel';
import { PRODUCT_NAME } from '../../../utils/productName';

export function HelpSettings() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Settings</h2>
        <p className="help-section-subtitle">
          Platform configuration for secrets, networking, authentication, Docker stack management, backups, and initial setup. Changes here affect all services on the workstation.
        </p>
      </div>

      <Panel title="Secrets">
        <div className="help-body">
          <p>The platform-managed secrets in <span className="help-code">docker/.env</span>: database and cache passwords, service keys and tokens. Only their names are listed. A value is never shown, and the page cannot download or export them. Needs the admin role when API enforcement is on.</p>
          <ul>
            <li><strong>Rotate</strong> — writes a new value and recreates the running services that use it. Some secrets cannot be rotated here.</li>
            <li><strong>Rotate All Secrets</strong> — rotates every secret that can be, after you type a confirmation</li>
            <li>Both are refused as "Busy", with nothing changed, during a loadout switch or stop (the message calls both a profile switch), another rotation, an image or config update, a rollback, a restart from Operations or Tools, or a start, stop or automatic restart of a GPU service. The message says which: wait until it has finished, then try again.</li>
            <li><strong>Last Rotated</strong> — rotations made on this page or through the API. "Not recorded" does not mean never rotated.</li>
          </ul>
          <div className="help-warn">
            <strong>Security:</strong> <span className="help-code">docker/.env</span> on the host holds every credential. A backup of it is as sensitive as the file itself.
          </div>
        </div>
      </Panel>

      <Panel title="Network">
        <div className="help-body">
          <p>The network as it is now. Nothing here can be changed; what cannot be read is shown as unknown.</p>
          <ul>
            <li><strong>WireGuard</strong> — whether the tunnel is connected, and the number of peers</li>
            <li><strong>Caddy Proxy</strong> — the state of the reverse proxy container</li>
            <li><strong>Interfaces</strong> — network interfaces as the Loadout Manager sees them</li>
            <li><strong>Mode</strong> — workstation or appliance</li>
          </ul>
          <div className="help-tip">
            <strong>Tip:</strong> To restrict management access, dry run <span className="help-code">sudo scripts/setup-ufw.sh --allow-from &lt;CIDR&gt; --docker-user</span> on the host, then add <span className="help-code">--apply</span>. Read <span className="help-code">docs/runbooks/ufw-setup.md</span> first. The firewall is not on until you apply it.
          </div>
        </div>
      </Panel>

      <Panel title="Auth">
        <div className="help-body">
          <p>Whether the Authentik sign-in service is running, the port it is published on, and an <strong>Open ↗</strong> link to it from this browser.</p>
          <p>Users and admin roles are not managed here: the panel links to <strong>Admin → Users</strong>, the one place to create, edit, promote, demote and delete users.</p>
        </div>
      </Panel>

      <Panel title="Configuration">
        <div className="help-body">
          <p>Edits the settings in <span className="help-code">docker/.env</span> that are safe to change from the browser. Secret values are masked. Saving shows which services are recreated to apply the change. Needs the admin role when API enforcement is on.</p>
        </div>
      </Panel>

      <Panel title="Stack Management">
        <div className="help-body">
          <p>The container images of the {PRODUCT_NAME} services:</p>
          <ul>
            <li><strong>Update Images</strong> — pulls the images and recreates the running services whose image changed. GPU services and databases are not recreated.</li>
            <li><strong>Refresh</strong> — reads the list of images again</li>
            <li><strong>Roll back</strong> — puts a service back on an earlier image, where one is available</li>
          </ul>
          <p>New versions of the compose files and scripts come from the Git repository and are applied on the host with <span className="help-code">bash scripts/update.sh</span>.</p>
          <div className="help-warn">
            <strong>Warning:</strong> An update can restart services, and it takes no backup first. Run a backup before you update.
          </div>
        </div>
      </Panel>

      <Panel title="Backups">
        <div className="help-body">
          <p>Backups are made by <span className="help-code">scripts/backup.sh</span>: named volumes, service data, database dumps and configs, but not model weights. Datasets (<span className="help-code">/data/datasets</span>) are included only with <span className="help-code">BACKUP_INCLUDE_DATASETS=true</span> in <span className="help-code">docker/.env</span>; otherwise each run lists them as skipped. Documents, generated images and audio, and the Unsloth and OpenHands work folders are never included; a run lists those that hold files as skipped, and the model folders too. On the host, a systemd timer runs it nightly once <span className="help-code">scripts/install-backup-timer.sh</span> has installed it. This page shows:</p>
          <ul>
            <li><strong>Warnings</strong> — at the top of the section: the last finished run failed, no run has succeeded for more than 26 hours, or there is no finished run that can be read (no data is not a pass)</li>
            <li><strong>Last backup, schedule and destination</strong> — the schedule and timer state are shown where they can be read. They are not editable here: on the host, re-run <span className="help-code">scripts/install-backup-timer.sh</span> with <span className="help-code">BACKUP_ONCALENDAR</span> set. A setting you leave out stays as installed</li>
            <li><strong>Run Backup Now</strong> — starts a full backup (not offered in appliance mode). It carries on if you leave the page</li>
            <li><strong>History</strong> — the last 10 runs with size, status and anything skipped; <strong>Show more</strong> lists older ones. A run can be deleted, and a failed one retried</li>
          </ul>
          <p>There is no restore button: each run&apos;s <span className="help-code">MANIFEST.txt</span> has the manual restore steps. Retention is not a setting: a run that succeeds removes runs older than 30 days, but always keeps the newest 7 full backups.</p>
          <div className="help-tip">
            <strong>Best practice:</strong> Run a backup before a major change (loadout switch, system update, new user setup), and check that it succeeded.
          </div>
        </div>
      </Panel>

      <Panel title="Platform Setup">
        <div className="help-body">
          <p>Shows whether the first-boot wizard has been completed, and what decided that.</p>
          <ul>
            <li><strong>Re-run First-Boot Wizard</strong> — removes the setup completion marker and opens the wizard at <span className="help-code">/#/setup</span>. It changes no secret, file or service by itself. Not offered in appliance mode; needs the admin role when API enforcement is on.</li>
          </ul>
        </div>
      </Panel>
    </div>
  );
}
