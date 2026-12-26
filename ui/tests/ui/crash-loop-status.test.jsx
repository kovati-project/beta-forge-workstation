// A service Docker keeps restarting is "crash_loop" in GET /api/services, with
// the restart count in status_detail. Every place that shows a service status
// says so, and its switch is on, so that it can be stopped: a start does nothing
// to a restarting container.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';
import * as d from '../../tools/mock-api/data.js';

const WHY = 'restarted 7 times, last exit code 1';

function services(name, patch) {
  const list = d.services();
  list[name] = { ...list[name], status: 'crash_loop', status_detail: WHY, ...patch };
  return { 'GET /api/services': () => list };
}

const card = (container, name) => [...container.querySelectorAll('.service-card')]
  .find((c) => c.querySelector('.service-name')?.textContent === name);

const toggle = (element) => element.querySelector('input[role="switch"]');

const mcpCard = (container, name) => [...container.querySelectorAll('.mcp-card')]
  .find((c) => c.querySelector('.card-name')?.textContent === name);

describe('a service in a crash loop', () => {
  it('Tools shows a red Crash loop tag, the reason and a switch that stops it', async () => {
    const { api, container } = await renderPage('/tools', { overrides: services('searxng') });
    const row = card(container, 'searxng').querySelector('.service-card-row');

    expect(row.textContent).toContain('Crash loop');
    expect(row.querySelector('.dot-status').className).toMatch(/dot-red/);
    expect(row.querySelector('.service-status-detail').textContent).toBe(WHY);
    expect(toggle(row).checked).toBe(true);
    expect(toggle(row).disabled).toBe(false);
    // A recreate applies a corrected docker/.env value.
    expect(row.querySelector('[aria-label="Restart searxng"]')).not.toBeNull();

    await act(async () => { fireEvent.click(toggle(row)); });
    await answer(api, 'Stop', 'Stop searxng?');
    await settle(api);

    const sent = api.calls.map((c) => `${c.method} ${c.path}`);
    expect(sent).toContain('POST /api/services/searxng/stop');
    expect(sent).not.toContain('POST /api/services/searxng/start');
  });

  it('can be stopped though the host opted it out', async () => {
    const { container } = await renderPage('/tools', {
      overrides: services('searxng', { disabled_reason: 'listed in DISABLED_SERVICES' }),
    });
    const found = card(container, 'searxng');

    expect(toggle(found).disabled).toBe(false);
    expect(found.querySelector('.service-card-row').textContent).toContain('Crash loop');
  });

  it('a single restart is on too, so it is not "started" again', async () => {
    const { container } = await renderPage('/tools', {
      overrides: services('searxng', { status: 'restarting', status_detail: null }),
    });

    expect(toggle(card(container, 'searxng')).checked).toBe(true);
  });

  // A slow model load runs for minutes before it dies; a restarting container's
  // log stream ends at once.
  it.each([
    ['follows the log while the container runs', 600, false],
    ['does not follow it between two tries', 0, true],
  ])('the open card %s', async (_what, uptime, paused) => {
    const { container } = await renderPage('/tools?focus=searxng', {
      overrides: services('searxng', { uptime_seconds: uptime }),
    });

    expect(Boolean(card(container, 'searxng').querySelector('.logs-paused'))).toBe(paused);
  });

  it('the Dashboard tile is red, says it in words and counts as an error', async () => {
    const { container } = await renderPage('/dashboard', { overrides: services('searxng') });
    const tile = [...container.querySelectorAll('.service-tile')]
      .find((t) => t.querySelector('.service-tile-name')?.textContent === 'searxng');

    expect(tile.querySelector('.dot-status').className).toMatch(/dot-red/);
    expect(tile.querySelector('.service-tile-detail').textContent).toBe(WHY);
    expect(tile.getAttribute('aria-label')).toContain(`searxng: crash loop (${WHY})`);
  });

  it('Expose shows it in the endpoint table', async () => {
    const { container } = await renderPage('/expose', { overrides: services('whisper-stt') });
    const row = [...container.querySelectorAll('.openai-section tr')]
      .find((r) => r.querySelector('.service-name')?.textContent === 'whisper-stt');
    const cell = row.querySelector('.status-cell');

    expect(cell.textContent).toContain('crash loop');
    expect(cell.querySelector('.dot-status').className).toMatch(/dot-red/);
    expect(cell.querySelector('.endpoint-status-detail').textContent).toBe(WHY);
  });

  it('the MCP card says so and stops it', async () => {
    const { api, container } = await renderPage('/expose', { overrides: services('mcp-filesystem') });
    const found = mcpCard(container, 'mcp-filesystem');
    const button = found.querySelector('.toggle-btn');

    expect(found.textContent).toContain(`Crash loop: ${WHY}`);
    expect(found.querySelector('.dot-status').className).toMatch(/dot-red/);
    expect(button.getAttribute('aria-pressed')).toBe('true');

    await act(async () => { fireEvent.click(button); });
    await answer(api, 'Stop', 'Stop mcp-filesystem?');
    await settle(api);

    expect(api.calls.map((c) => `${c.method} ${c.path}`))
      .toContain('POST /api/services/mcp-filesystem/stop');
  });
});
