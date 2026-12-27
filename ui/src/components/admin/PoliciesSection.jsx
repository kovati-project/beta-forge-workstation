import { Unavailable } from '../Unavailable';

const POLICY_LABELS = {
  require_auth: 'API access requires credentials',
  trusted_proxies: 'Trusted proxies (identity header)',
  identity_header: 'Identity header',
  open_without_credentials: 'Routes open without credentials (everything else is protected)',
  admin_only_prefixes: 'Admin-only route prefixes',
  writes_protected: 'Methods that need credentials',
};

// Why require_auth is on (require_auth_source): appliance mode enforces sign-in
// whatever LOADOUT_REQUIRE_AUTH says (#723).
const AUTH_SOURCE_TEXT = {
  env: 'LOADOUT_REQUIRE_AUTH',
  appliance: 'appliance mode',
  both: 'LOADOUT_REQUIRE_AUTH and appliance mode',
};

const policyValue = (key, value, all) => {
  const why = key === 'require_auth' && value === true && AUTH_SOURCE_TEXT[all.require_auth_source];
  if (why) return `Yes (${why})`;
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.join(', ') || 'none';
  return String(value);
};

export function PoliciesSection({ policies, policiesReason, failed }) {
  return (
    <div className="admin-section">
      <h2>Security Policies</h2>

      {policiesReason ? (
        <Unavailable key={failed.key('policies')} role={failed.role('policies')} what="security policies" reason={policiesReason} />
      ) : policies && (
        <>
          <p className="muted">Enforced by loadout-manager: {policies.source}</p>
          <div className="policies-grid">
            {Object.entries(policies.policies || {}).filter(([key]) => key !== 'require_auth_source').map(([key, value]) => (
              <div className="policy-item" key={key}>
                <span className="policy-key">{POLICY_LABELS[key] || key}</span>
                <span className={`policy-value ${value === true ? 'yes' : value === false ? 'no' : ''}`}>
                  {policyValue(key, value, policies.policies)}
                </span>
              </div>
            ))}
          </div>
          {policies.not_reported && <p className="muted">{policies.not_reported}</p>}
        </>
      )}
    </div>
  );
}
