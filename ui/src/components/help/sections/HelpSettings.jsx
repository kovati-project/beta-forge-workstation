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
          <p>Manages the 14 environment variables and cryptographic secrets used across all services. Examples: PostgreSQL password, encryption keys, API tokens for external integrations.</p>
          <ul>
            <li><strong>Mask/Reveal</strong> — secrets are hidden by default. Click the eye icon on a specific secret to reveal its value temporarily.</li>
            <li><strong>Download Backup</strong> — exports all secrets as a <span className="help-code">.env</span> file for offline safekeeping.</li>
          </ul>
          <div className="help-warn">
            <strong>Security:</strong> Never share the downloaded <span className="help-code">.env</span> backup. It contains all credentials needed to fully access the system. Store it encrypted (e.g., in a password manager).
          </div>
        </div>
      </Panel>

      <Panel title="Network">
        <div className="help-body">
          <p>Network configuration for external access:</p>
          <ul>
            <li><strong>WireGuard public/private keys</strong> — VPN tunnel credentials for secure remote access</li>
            <li><strong>Caddy toggle</strong> — enable or disable the Caddy reverse proxy</li>
            <li><strong>TLS certificate info</strong> — current certificate status and expiration date</li>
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

      <Panel title="Stack Management">
        <div className="help-body">
          <p>Controls the Docker Compose stacks that make up the {PRODUCT_NAME} service layer:</p>
          <ul>
            <li><strong>List stacks</strong> — shows all compose stacks and their current state (running, stopped, degraded)</li>
            <li><strong>Update from repo</strong> — pulls the latest compose file definitions from the Git repository and applies changes (equivalent to <span className="help-code">docker compose pull && docker compose up -d</span>)</li>
            <li><strong>Force rebuild</strong> — rebuilds service images from scratch, ignoring the layer cache</li>
            <li><strong>Prune unused</strong> — removes dangling images and orphaned volumes to free disk space</li>
          </ul>
          <div className="help-warn">
            <strong>Warning:</strong> Force rebuilding images is time-consuming (15–45 minutes) and will take the affected services offline. Only use this if standard updates are failing.
          </div>
        </div>
      </Panel>

      <Panel title="Backups">
        <div className="help-body">
          <p>Backups of volumes, service data, databases and configs. Model weights are not included.</p>
          <ul>
            <li><strong>Run Backup Now</strong> — starts a full backup and shows its output. There is one kind of backup.</li>
            <li><strong>History</strong> — the last 10 runs with date, size and result. A run can be deleted here.</li>
            <li><strong>Restore</strong> — by hand on the host, not from this page. Each run has a <span className="help-code">MANIFEST.txt</span> with the commands.</li>
            <li><strong>Retention</strong> — runs older than 30 days are deleted after a backup. This cannot be changed here.</li>
            <li><strong>Schedule</strong> — shown here, set on the host with <span className="help-code">scripts/install-backup-timer.sh</span></li>
          </ul>
          <div className="help-tip">
            <strong>Best practice:</strong> Take a manual backup before any major change (loadout switch, system update, new user setup).
          </div>
        </div>
      </Panel>

      <Panel title="Platform Setup">
        <div className="help-body">
          <p>Re-runs or resets the first-boot setup wizard:</p>
          <ul>
            <li><strong>Re-run Setup Wizard</strong> — navigate back to <span className="help-code">/#/setup</span> to step through hardware detection, loadout selection, secrets generation, and network configuration again</li>
            <li><strong>Verify Prerequisites</strong> — checks that all system requirements are still met (GPU drivers, Docker, required ports free)</li>
            <li><strong>Reset Setup State</strong> — clears the setup completion flag, allowing the wizard to run again on next page load. Use this if setup was interrupted or the system was reconfigured from scratch.</li>
          </ul>
        </div>
      </Panel>
    </div>
  );
}
