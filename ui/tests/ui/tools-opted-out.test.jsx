// A service the host opted out of (DISABLED_SERVICES; disabled_reason in
// GET /api/services) cannot be started, but a running one can still be stopped.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const REASON = 'openhands is listed in DISABLED_SERVICES in docker/.env';
const row = (status, reason = null) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: reason,
});
const open = (path, services) => renderPage(path, { overrides: { 'GET /api/services': () => services } });
const card = (container, name) => container.querySelector(`#svc-${name}`);
const toggle = (container, name) => card(container, name).querySelector('input[type="checkbox"]');

describe('Opted-out services', () => {
  it('cannot be started from the Tools page, and says why', async () => {
    const { container, api } = await open('/tools', {
      openhands: row('stopped', REASON), searxng: row('stopped'),
    });
    expect(toggle(container, 'openhands').disabled).toBe(true);
    expect(toggle(container, 'openhands').closest('label').title).toBe(REASON);
    expect(card(container, 'openhands').textContent).toMatch(/OPTED OUT/);
    expect(toggle(container, 'searxng').disabled).toBe(false);
    expect(card(container, 'searxng').textContent).not.toMatch(/OPTED OUT/);

    await act(async () => {
      fireEvent.click(card(container, 'openhands').querySelector('.service-expand-btn'));
    });
    await settle(api);
    expect(card(container, 'openhands').querySelector('.service-card-expanded').textContent).toContain(REASON);
  });

  it('can still be stopped while it runs', async () => {
    const { container } = await open('/tools', { openhands: row('running', REASON) });
    expect(toggle(container, 'openhands').disabled).toBe(false);
  });

  it('has no start button on the Expose page', async () => {
    const reason = 'mcp-fetch is listed in DISABLED_SERVICES in docker/.env';
    const { container } = await open('/expose', {
      'mcp-fetch': row('stopped', reason), 'mcp-browser': row('running', reason),
      'mcp-filesystem': row('stopped'),
    });
    const button = (name) => container.querySelector(`button[aria-label="${name} running"]`);
    expect(button('mcp-fetch').disabled).toBe(true);
    expect(button('mcp-fetch').title).toBe(reason);
    expect(button('mcp-browser').disabled).toBe(false);   // running: stop it
    expect(button('mcp-filesystem').disabled).toBe(false);
  });
});
