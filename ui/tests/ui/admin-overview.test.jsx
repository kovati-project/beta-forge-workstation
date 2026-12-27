// Admin > Overview: the link to Authentik is one a browser can open, and the tiles
// give the numbers they are named after.
import { within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/refusals.js';

// What the real API reports: the address the backend reaches Authentik by.
const INTERNAL = 'http://host.docker.internal:9080';
const STATUS = { 'GET /api/admin/status': () => ({ authentik: 'ready', url: INTERNAL, token_configured: true }) };

async function overview(overrides = {}) {
  const view = await renderPage('/admin', { overrides: { ...STATUS, ...overrides } });
  const tile = (name) => within(view.container).getByRole('heading', { name }).parentElement;
  const value = (name) => tile(name).querySelector('.status-value').textContent;
  const link = () => within(view.container).getByRole('link', { name: 'Open Authentik Admin Panel' });
  return { ...view, tile, value, link };
}

describe('Admin > Overview: the Authentik admin panel link', () => {
  it('goes to the browser address, not to the one the API uses', async () => {
    const { link } = await overview();
    expect(link().getAttribute('href')).toBe('https://auth.ai.local/if/admin/');
  });

  it('is there also when the status cannot be read', async () => {
    const { link } = await overview({ 'GET /api/admin/status': () => error(500, 'boom') });
    expect(link().getAttribute('href')).toBe('https://auth.ai.local/if/admin/');
  });
});

describe('Admin > Overview: the tiles', () => {
  it('counts people who are not deactivated, not service accounts', async () => {
    const account = (pk, type, is_active = true) => ({ pk, username: `u${pk}`, type, is_active });
    const users = [
      account(1, 'internal'), account(2, 'external'), account(3, 'internal', false),
      account(4, 'service_account'), account(5, 'internal_service_account'),
      // Not known to be a service account: still counted.
      account(6, undefined),
    ];
    const { value, container } = await overview({ 'GET /api/admin/users': () => ({ users }) });
    expect(value('Active Users')).toBe('3');
    // The Users tab lists every account, and says so.
    expect(within(container).getByRole('tab', { name: 'Users (6)' })).toBeTruthy();
  });

  it('gives every event Authentik holds, not only the ones that were fetched', async () => {
    const logs = Array.from({ length: 50 }, (_, i) => ({ event: 'login', user: `u${i}` }));
    const { value } = await overview({ 'GET /api/admin/auth-logs': () => ({ logs, total: 1234 }) });
    expect(value('Auth Events')).toBe('1234');
  });

  it('gives a total of none as 0', async () => {
    const { value } = await overview({ 'GET /api/admin/auth-logs': () => ({ ...d.adminLogs(), logs: [], total: 0 }) });
    expect(value('Auth Events')).toBe('0');
  });
});
