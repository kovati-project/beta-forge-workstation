// Admin › Security Policies says why API access requires credentials (#723):
// appliance mode enforces sign-in whatever LOADOUT_REQUIRE_AUTH says, so a bare
// "No" from the switch alone gave the wrong picture.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { adminPolicies } from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';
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

  it('reads "No" when auth is off, whatever the source says', async () => {
    const { row } = await requireAuthRow(withAuth(false, 'appliance'));
    expect(row.querySelector('.policy-value').textContent).toBe('No');
  });

  it('shows the reason only on the require_auth row', async () => {
    const body = adminPolicies();
    const overrides = { 'GET /api/admin/security-policies': () => ({
      ...body, policies: { ...body.policies, require_auth: true, require_auth_source: 'appliance', extra_flag: true },
    }) };
    const { container } = await renderPage('/admin/policies', { overrides });
    const extra = [...container.querySelectorAll('.policy-item')]
      .find((r) => r.querySelector('.policy-key').textContent === 'extra_flag');
    expect(extra.querySelector('.policy-value').textContent).toBe('Yes');
  });

  it('reads plain "Yes" from a backend that sends no source', async () => {
    const { row } = await requireAuthRow(withAuth(true, undefined));
    expect(row.querySelector('.policy-value').textContent).toBe('Yes');
  });

  // docker/.env cannot be read (#708). The source has no wording of its own yet.
  it('reads "Yes" for a source it has no text for, such as "unreadable"', async () => {
    const { row } = await requireAuthRow(withAuth(true, 'unreadable'));
    expect(row.querySelector('.policy-value').textContent).toBe('Yes');
    expect(row.querySelector('.policy-value').className).toMatch(/\byes\b/);
  });

  // While it is unreadable and sign-in is on, the request itself is refused.
  it('says that sign-in is required when the policies are refused with 503', async () => {
    const message = 'Access settings are unavailable: docker/.env cannot be read, so sign-in is required '
      + 'and requests that need it are refused. Fix the file on the host (docs/security-api-access.md).';
    const { container } = await renderPage('/admin/policies', { overrides: {
      'GET /api/admin/security-policies': () => error(503, message),
    } });
    expect(container.querySelector('.unavailable-reason').textContent).toBe(message);
    expect(container.querySelectorAll('.policy-item')).toHaveLength(0);
  });
});

// jsdom does no layout, so textContent cannot show clipping: check the CSS instead.
// The longest value, "Yes (LOADOUT_REQUIRE_AUTH and appliance mode)", is wider
// than a card, so the value must wrap, never be cut off or hidden (#726 review).
describe('Security Policies: values wrap instead of being clipped', () => {
  const css = readFileSync(join(process.cwd(), 'src/components/AdminPanel.css'), 'utf8');
  const rulesFor = (selector) => [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)]
    .filter(([, sel]) => sel.split(',').some((s) => s.trim().startsWith(selector)))
    .map(([, , body]) => body);

  it.each(['.policy-value', '.policy-item', '.policy-key', '.policies-grid'])('%s neither clips nor forbids wrapping', (selector) => {
    const bodies = rulesFor(selector);
    expect(bodies.length).toBeGreaterThan(0);
    for (const body of bodies) {
      expect(body).not.toMatch(/white-space\s*:\s*(nowrap|pre)\b/);
      expect(body).not.toMatch(/text-overflow\s*:/);
      expect(body).not.toMatch(/overflow(-x)?\s*:\s*(hidden|clip)/);
      expect(body).not.toMatch(/-webkit-line-clamp|line-clamp/);
    }
  });

  it('.policy-value breaks long words and may shrink in its card', () => {
    const body = rulesFor('.policy-value').join(';');
    expect(body).toMatch(/overflow-wrap\s*:\s*anywhere/);
    expect(body).toMatch(/min-width\s*:\s*0/);
    expect(rulesFor('.policy-item').join(';')).toMatch(/flex-wrap\s*:\s*wrap/);
    // An unlabelled policy is shown by its key, one word wider than a card.
    expect(rulesFor('.policy-key').join(';')).toMatch(/overflow-wrap\s*:\s*anywhere/);
  });
});
