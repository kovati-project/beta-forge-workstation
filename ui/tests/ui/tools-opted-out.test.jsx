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

  // #24: Label Studio is off on the host. Off on purpose is not down: gray and
  // "opted out" on the Dashboard, not an error in the top bar, no dead Open button.
  describe('Label Studio opted out (#24)', () => {
    const LS = 'label-studio is listed in DISABLED_SERVICES in docker/.env, so this host does not start it';
    const services = (status) => ({
      'label-studio': { ...row(status, LS), port: 8081 }, searxng: row('running'),
    });
    const tile = (container, name) => [...container.querySelectorAll('.service-tile')]
      .find((t) => t.querySelector('.service-tile-name').textContent === name);

    it.each(['stopped', 'error'])('is an opted-out tile on the Dashboard when %s', async (status) => {
      const { container } = await open('/dashboard', services(status));
      const t = tile(container, 'label-studio');
      expect(t.getAttribute('aria-label')).toBe('label-studio: opted out. Show in Tools');
      expect(t.querySelector('.service-tile-detail').textContent).toBe('opted out');
      expect(t.querySelector('.dot-status').className).toContain('dot-gray');
      expect(t.title).toBe(LS);
    });

    it.each(['restarting', 'paused'])('is shown as it is on the Dashboard and counted when %s', async (status) => {
      const { container } = await open('/dashboard', services(status));
      const t = tile(container, 'label-studio');
      expect(t.getAttribute('aria-label')).toBe(`label-studio: ${status}. Show in Tools`);
      expect(t.querySelector('.service-tile-detail')).toBeNull();
      expect(t.className).not.toContain('opted-out');
    });

    it('is shown as it is on the Dashboard while it still runs', async () => {
      const { container } = await open('/dashboard', services('running'));
      const t = tile(container, 'label-studio');
      expect(t.getAttribute('aria-label')).toBe('label-studio: running. Show in Tools');
      expect(t.querySelector('.service-tile-detail')).toBeNull();
    });

    it('is not counted as an error in the top bar', async () => {
      const { container } = await open('/dashboard', services('error'));
      const tags = container.querySelector('.topbar-right').textContent;
      expect(tags).not.toMatch(/error/);
      expect(tags).toMatch(/1 idle/);
    });

    it('a service that is not opted out and in error still is', async () => {
      const { container } = await open('/dashboard', { 'label-studio': row('error'), searxng: row('running') });
      expect(container.querySelector('.topbar-right').textContent).toMatch(/1 error/);
    });

    it('has a gray status and no Open button on the Tools page', async () => {
      const { container } = await open('/tools', services('error'));
      const c = card(container, 'label-studio');
      expect(c.textContent).toMatch(/OPTED OUT/);
      expect(c.querySelector('.dot-status').className).toContain('dot-gray');
      expect([...c.querySelectorAll('button')].some((b) => /Open/.test(b.textContent))).toBe(false);
      expect(toggle(container, 'label-studio').disabled).toBe(true);
    });

    it('keeps its Open button while it runs', async () => {
      const { container } = await open('/tools', services('running'));
      expect([...card(container, 'label-studio').querySelectorAll('button')].some((b) => /Open/.test(b.textContent))).toBe(true);
    });
  });
});
