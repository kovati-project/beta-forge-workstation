// A service the host opted out of (DISABLED_SERVICES; disabled_reason in
// GET /api/services) cannot be started, but a running one can still be stopped.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

const REASON = 'openhands is listed in DISABLED_SERVICES in docker/.env';
const row = (status, reason = null) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: reason,
});
const open = (path, services) => renderPage(path, { overrides: { 'GET /api/services': () => services } });
const card = (container, name) => container.querySelector(`#svc-${name}`);
const toggle = (container, name) => card(container, name).querySelector('input[type="checkbox"]');
// The text a screen reader reads after the control's name (aria-describedby).
const description = (el) => el.ownerDocument.getElementById(el.getAttribute('aria-describedby'))?.textContent;

describe('Opted-out services', () => {
  it('cannot be started from the Tools page, and says why', async () => {
    const { container } = await open('/tools', {
      openhands: row('stopped', REASON), searxng: row('stopped'),
    });
    expect(toggle(container, 'openhands').disabled).toBe(true);
    expect(toggle(container, 'openhands').closest('label').title).toBe(REASON);
    expect(card(container, 'openhands').textContent).toMatch(/OPTED OUT/);
    expect(toggle(container, 'searxng').disabled).toBe(false);
    expect(card(container, 'searxng').textContent).not.toMatch(/OPTED OUT/);

  });

  // A disabled control takes no focus and a title is mouse only: the reason is
  // text on the card, tied to the toggle.
  it('shows the reason on the card and describes the toggle with it', async () => {
    const { container } = await open('/tools', {
      openhands: row('stopped', REASON), searxng: row('stopped'),
    });
    expect(card(container, 'openhands').querySelector('.service-card-expanded')).toBeNull();
    expect(card(container, 'openhands').textContent).toContain(REASON);
    expect(description(toggle(container, 'openhands'))).toContain(REASON);
    expect(toggle(container, 'searxng').hasAttribute('aria-describedby')).toBe(false);
  });

  // display: none took every toggle out of the tab order and the accessibility tree.
  it('keeps the toggle input in the accessibility tree', async () => {
    const style = document.createElement('style');
    style.textContent = readFileSync(join(process.cwd(), 'src/components/Toggle.css'), 'utf8');
    document.head.append(style);
    try {
      const { container } = await open('/tools', { searxng: row('stopped') });
      const computed = getComputedStyle(toggle(container, 'searxng'));
      expect(computed.display).not.toBe('none');
      expect(computed.visibility).not.toBe('hidden');
    } finally {
      style.remove();
    }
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
    expect(description(button('mcp-fetch'))).toContain(reason);
    expect(button('mcp-filesystem').hasAttribute('aria-describedby')).toBe(false);
    expect(button('mcp-browser').disabled).toBe(false);   // running: stop it
    expect(button('mcp-filesystem').disabled).toBe(false);
  });
});
