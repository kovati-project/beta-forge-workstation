// Admin › Security Policies says why API access requires credentials (#723):
// appliance mode enforces sign-in whatever LOADOUT_REQUIRE_AUTH says, so a bare
// "No" from the switch alone gave the wrong picture.
import { describe, expect, it } from 'vitest';
import { adminPolicies } from '../../tools/mock-api/data.js';
import { renderPage } from './helpers.jsx';

const withAuth = (require_auth, require_auth_source) => {
  const body = adminPolicies();
  return { 'GET /api/admin/security-policies': () => ({ ...body, policies: { ...body.policies, require_auth, require_auth_source } }) };
};

async function requireAuthRow(overrides) {
  const { container } = await renderPage('/admin/policies', { overrides });
  const rows = [...container.querySelectorAll('.policy-item')];
  const row = rows.find((r) => r.querySelector('.policy-key').textContent === 'API access requires credentials');
  return { row, keys: rows.map((r) => r.querySelector('.policy-key').textContent) };
}

describe('Security Policies: require_auth source', () => {
  it.each([
    ['appliance', 'Yes (appliance mode)'],
    ['env', 'Yes (LOADOUT_REQUIRE_AUTH)'],
    ['both', 'Yes (LOADOUT_REQUIRE_AUTH and appliance mode)'],
  ])('source %s reads "%s"', async (source, text) => {
    const { row, keys } = await requireAuthRow(withAuth(true, source));
    expect(row.querySelector('.policy-value').textContent).toBe(text);
    expect(row.querySelector('.policy-value').className).toMatch(/\byes\b/);
    // The source is shown in the require_auth row, not as a row of its own.
    expect(keys).not.toContain('require_auth_source');
  });

  it('reads "No" when nothing enforces auth', async () => {
    const { row } = await requireAuthRow(withAuth(false, null));
    expect(row.querySelector('.policy-value').textContent).toBe('No');
  });

  it('reads plain "Yes" from a backend that sends no source', async () => {
    const { row } = await requireAuthRow(withAuth(true, undefined));
    expect(row.querySelector('.policy-value').textContent).toBe('Yes');
  });
});
