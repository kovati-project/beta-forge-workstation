import { Link } from 'react-router-dom';
import { Panel } from '../../Panel';

export function HelpAdmin() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Admin</h2>
        <p className="help-section-subtitle">
          The Admin &amp; Security page manages users and API keys, and shows the OAuth2 applications, the access policy of the Loadout Manager API and recent sign-in events. All user identity is backed by Authentik: changes here are made in Authentik at once. Each tab has its own address (for example <Link to="/admin/users">#/admin/users</Link>), and <strong>Refresh</strong> reads every tab again. When the API requires credentials (see Security Policies below), only admins can use this page, and anyone else sees a note in place of the tabs that says who can; when it does not, everyone who can open the page can use it.
        </p>
      </div>

      <Panel title="Overview Tab">
        <div className="help-body">
          <p>A status dashboard for the identity and access system:</p>
          <ul>
            <li><strong>Authentication Service</strong> — <strong>Ready</strong> (green) when Authentik answers; otherwise red, with the reason: <strong>Token not configured</strong> (no <span className="help-code">AUTHENTIK_TOKEN</span>), <strong>Unreachable</strong> or <strong>Not ready</strong>. If Authentik is down, nobody can sign in to the services behind it.</li>
            <li><strong>Active Users</strong> — the number of accounts in Authentik that are not deactivated. Service accounts are not counted</li>
            <li><strong>OAuth2 Applications</strong> — the number of OAuth2 providers configured in Authentik</li>
            <li><strong>Auth Events</strong> — how many sign-ins, failed sign-ins, sign-outs and app authorizations Authentik’s event log holds (the Auth Logs tab lists the latest of them)</li>
          </ul>
          <p>A tile that could not be read shows a dash and the reason; the others are not affected. The <strong>Open Authentik Admin Panel</strong> link opens the Authentik web console at <span className="help-code">https://auth.ai.local</span>, for what this page does not offer (flows, policies, MFA, new applications).</p>
        </div>
      </Panel>

      <Panel title="Users Tab — Creating and Managing Accounts">
        <div className="help-body">
          <h3>Creating a new user</h3>
          <ol className="help-steps" style={{marginTop: 6}}>
            <li className="help-step">
              <span className="help-step-number">1</span>
              <div className="help-step-body">Click <strong>+ Create User</strong>, then fill in <strong>Username</strong>, <strong>Email</strong> and <strong>Password</strong>. Under <strong>Groups / roles</strong>, tick the Authentik groups the user should be in.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">2</span>
              <div className="help-step-body">Click <strong>Create User</strong>. The account is created in Authentik immediately and appears in the users table.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">3</span>
              <div className="help-step-body">Give the user their credentials. Password rules and MFA enrollment are set in Authentik, not here.</div>
            </li>
          </ol>
          <h3 style={{marginTop: 12}}>Editing a user</h3>
          <p><strong>Edit</strong> opens a form under the user&apos;s row: email, name, <strong>Active</strong> (an inactive account cannot sign in, and is marked <strong>deactivated</strong> in the table) and groups. A blank name is left as it was. <strong>Save</strong> writes only what you changed to Authentik; a change to the groups replaces the user&apos;s whole group list. While a save is running, the same user cannot be opened again.</p>
          <h3 style={{marginTop: 12}}>Admin role</h3>
          <p>The <strong>Role</strong> column shows <strong>admin</strong> for members of an Authentik superuser group. <strong>Promote</strong> adds a user to that group (<span className="help-code">AUTHENTIK_ADMIN_GROUP</span>, default "authentik Admins"); <strong>Demote</strong> removes them from every superuser group. Both ask first. The admin role of the Loadout Manager API is membership of <span className="help-code">LOADOUT_ADMIN_GROUP</span> (also "authentik Admins" by default): if the two settings name different groups, a user shown as admin here can still be refused there. The only active admin cannot be demoted, deleted, deactivated or edited out of the superuser group, so there is always someone who can undo a change.</p>
          <p>This is the only user-management screen; <Link to="/settings">Settings</Link> → Auth links here.</p>
          <h3 style={{marginTop: 12}}>Deleting a user</h3>
          <p>Click <strong>Delete</strong> in the user&apos;s row and confirm. The account is removed from Authentik, so it can no longer sign in to the services behind it.</p>
          <p>Accounts marked <strong>service account</strong> are used by apps, not people. They have no Delete button, because deleting one can break an app&apos;s sign-in; delete them in Authentik if you are sure. The same applies to an account marked <strong>unknown type</strong>.</p>
          <div className="help-warn" style={{marginTop: 8}}>
            <strong>Note:</strong> Deleting a user deletes no files. Models, datasets and checkpoints are shared by everyone, not kept per user, and this UI deletes no finished models (only incomplete model downloads, under Resources → Models). Apps with accounts of their own, such as Open WebUI, keep theirs.
          </div>
        </div>
      </Panel>

      <Panel title="OAuth2 Apps Tab">
        <div className="help-body">
          <p>Lists the OAuth2 providers configured in Authentik. The standard setup needs none per app: Caddy asks Authentik before it passes a request on (forward auth), through one proxy provider for all of them. Authentik counts that proxy provider as an OAuth2 provider, so it can appear here. Do not delete it: every app behind Caddy signs in through it.</p>
          <p>Each card shows the application name and:</p>
          <ul>
            <li><strong>Client ID</strong> — the application identifier</li>
            <li><strong>Redirect URIs</strong> — allowed callback URLs after login</li>
          </ul>
          <p>The tab is read-only. To register or change an application, use the Authentik web console (link in the Overview tab).</p>
        </div>
      </Panel>

      <Panel title="Security Policies Tab">
        <div className="help-body">
          <p>Read-only: the access policy the Loadout Manager API enforces, read from its live configuration (<span className="help-code">LOADOUT_REQUIRE_AUTH</span>, <span className="help-code">KOVATI_OS_MODE</span>, <span className="help-code">LOADOUT_TRUSTED_PROXIES</span> in <span className="help-code">docker/.env</span>).</p>
          <table className="help-table">
            <thead>
              <tr>
                <th>Setting</th>
                <th>Description</th>
              </tr>
            </thead>
            <tbody>
              <tr><td><strong>API access requires credentials</strong></td><td>Whether callers must sign in. <span className="help-code">LOADOUT_REQUIRE_AUTH</span> turns it on (off by default); appliance mode always requires credentials.</td></tr>
              <tr><td><strong>Trusted proxies (identity header)</strong></td><td>The addresses whose identity header the API believes; by default only Caddy, which sets it after Authentik has signed the user in.</td></tr>
              <tr><td><strong>Identity header</strong></td><td>The header that carries the signed-in user.</td></tr>
              <tr><td><strong>Routes open without credentials</strong></td><td>Everything else needs credentials when enforcement is on.</td></tr>
              <tr><td><strong>Methods that need credentials</strong></td><td>The request methods that change something.</td></tr>
              <tr><td><strong>Admin-only route prefixes</strong></td><td>Routes that need the admin role: a member of the <span className="help-code">LOADOUT_ADMIN_GROUP</span> group, by default &quot;authentik Admins&quot;, or an API key with full access.</td></tr>
            </tbody>
          </table>
          <p style={{marginTop: 8}}>Password rules, MFA and session lifetime are Authentik settings (its Admin interface, Flows and Policies). This page does not read or change them.</p>
        </div>
      </Panel>

      <Panel title="Auth Logs Tab">
        <div className="help-body">
          <p>The latest authentication events from Authentik&apos;s event log, newest first (up to 20). Each entry shows:</p>
          <ul>
            <li><strong>Timestamp</strong></li>
            <li><strong>User</strong></li>
            <li><strong>Event</strong> — <span className="help-code">login</span>, <span className="help-code">login_failed</span>, <span className="help-code">logout</span> or <span className="help-code">authorize_application</span></li>
            <li><strong>IP Address</strong></li>
            <li><strong>Application</strong> — which application the user was authorized for, where Authentik records one</li>
          </ul>
          <p>Failed logins are highlighted in red. A burst of failed logins from an unknown address may be a password-guessing attempt: look at it in Authentik, where lockout and other login policies are set.</p>
        </div>
      </Panel>

      <Panel title="API Keys Tab">
        <div className="help-body">
          <p>The same keys as <Link to="/expose">Expose</Link> → API Keys, managed from here too. A key opens the Loadout Manager API (port 8800) only, not the model endpoints or the other services. Keys have no owner: every admin sees and manages every key.</p>
          <p>Enter a key name, choose its access (<strong>Full access</strong> or <strong>Read-only</strong>) and click <strong>Generate</strong>. The key is shown once; copy it then. If you go to another page before it appears, a notice says so; after a reload of the browser page nothing does. Either way the key exists: revoke it and generate a new one. <strong>Revoke</strong> deletes a key after you confirm, and anything using it loses access at once. To replace a key, generate the new one and move what uses it over first, then revoke the old one.</p>
        </div>
      </Panel>
    </div>
  );
}
