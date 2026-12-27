// #400: stopping an MCP server asks first and is sent once; the Backups panel
// re-reads "Last backup" and drops an old error.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { reply, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Expose > MCP servers: stop', () => {
  const STOP = '/api/services/mcp-filesystem/stop';

  async function open(overrides) {
    const view = await renderPage('/expose', { overrides });
    const card = () => [...view.container.querySelectorAll('.mcp-card')]
      .find((c) => c.textContent.includes('mcp-filesystem'));
    const toggle = () => card().querySelector('.toggle-btn');
    const stop = () => within(screen.getByRole('dialog', { name: 'Stop mcp-filesystem?' }))
      .getByRole('button', { name: 'Stop' });
    return { ...view, card, toggle, stop };
  }

  it('asks first; Cancel sends nothing', async () => {
    const t = await open();
    await click(t.api, t.toggle());
    const dialog = screen.getByRole('dialog', { name: 'Stop mcp-filesystem?' });
    await click(t.api, within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(t.api.callsTo(STOP, 'POST')).toHaveLength(0);
    expect(buttonState(t.toggle())).toBe('ready');
  });

  it('sends one stop for two clicks, and a poll does not flip the dot back meanwhile', async () => {
    fakePollTimers();
    let release;
    const t = await open({ [`POST ${STOP}`]: () => new Promise((r) => { release = r; }) });
    const button = t.toggle();
    await act(async () => {
      fireEvent.click(button);
      fireEvent.click(button);
    });
    await act(async () => { fireEvent.click(t.stop()); });
    // the shared poll still answers "running"
    await act(async () => { vi.advanceTimersByTime(10100); });
    await act(async () => { await new Promise((r) => setTimeout(r, 100)); });
    expect(t.api.callsTo(STOP, 'POST')).toHaveLength(1);
    expect(t.card().querySelector('.dot-status').className).toMatch(/dot-amber/);
    expect(buttonState(t.toggle())).toBe('busy');
    await act(async () => { release({ status: 'stopping' }); });
    await settle(t.api);
    // ended: what the server says is shown again
    expect(t.card().querySelector('.dot-status').className).toMatch(/dot-green/);
    expect(buttonState(t.toggle())).toBe('ready');
  });

  it('a refused stop says why and drops the pending status', async () => {
    const t = await open({ [`POST ${STOP}`]: () => reply(409, { detail: 'a switch is in progress' }) });
    await click(t.api, t.toggle());
    await click(t.api, t.stop());
    expect(pageText(document.body)).toMatch(/Failed to stop mcp-filesystem: a switch is in progress/);
    expect(t.card().querySelector('.dot-status').className).toMatch(/dot-green/);
  });
});

describe('Settings > Backups stays current', () => {
  const entry = (id, date) => ({ id, date, size: '1 GB', status: 'success', skipped: [] });

  async function open(overrides = {}) {
    let backups = [entry('new', '2026-12-24 06:00'), entry('old', '2026-12-23 06:00')];
    const view = await renderPage('/settings', {
      overrides: {
        'GET /api/backup/history': () => ({ backups }),
        'GET /api/backup/config': () => ({ ...d.backupConfig(), last_backup: backups[0] || null }),
        'DELETE /api/backup/new': () => { backups = backups.filter((b) => b.id !== 'new'); return { status: 'deleted' }; },
        'POST /api/backup/run': () => {
          backups = [entry('run', '2026-12-25 09:00'), ...backups];
          return sse(['✓ Backup complete']);
        },
        ...overrides,
      },
    });
    const section = view.container.querySelector('.backups-section');
    const lastBackup = () => [...section.querySelectorAll('.config-row')]
      .find((r) => r.textContent.startsWith('Last backup')).textContent;
    const remove = async (date) => {
      await click(view.api, within(section).getByRole('button', { name: `Delete backup from ${date}` }));
      await click(view.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    };
    return { ...view, section, lastBackup, remove };
  }

  it('after deleting the newest backup', async () => {
    const t = await open();
    expect(t.lastBackup()).toMatch(/2026-12-24/);
    await t.remove('2026-12-24 06:00');
    expect(t.lastBackup()).toMatch(/2026-12-23/);
  });

  it('after Run Backup Now', async () => {
    const t = await open();
    await click(t.api, within(t.section).getByRole('button', { name: 'Run Backup Now' }));
    await click(t.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }));
    expect(t.lastBackup()).toMatch(/2026-12-25/);
  });

  it('a later successful delete clears the error', async () => {
    const t = await open({ 'DELETE /api/backup/old': () => reply(500, { detail: 'disk error' }) });
    await t.remove('2026-12-23 06:00');
    expect(within(t.section).getByRole('alert').textContent).toBe('Failed to delete backup: disk error');
    await t.remove('2026-12-24 06:00');
    expect(within(t.section).queryByRole('alert')).toBeNull();
  });

  it('keeps the panel when the config cannot be re-read, and says so', async () => {
    let failing = false;
    const t = await open({
      'GET /api/backup/config': () => (failing ? reply(500, { detail: 'boom' }) : d.backupConfig()),
    });
    failing = true;
    await t.remove('2026-12-24 06:00');
    expect(within(t.section).getByRole('alert').textContent).toBe('Could not refresh the last backup: boom');
    expect(within(t.section).getByRole('button', { name: 'Run Backup Now' })).toBeTruthy();
  });
});
