// The Run Backup buttons (Operations > Maintenance, Settings > Backups, Resources >
// Storage) are one hook: they ask first, keep the log, and say how the run ended,
// skips and failures included (#283).
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';
import { reply, sse } from '../../tools/mock-api/index.js';

afterEach(() => { vi.restoreAllMocks(); });

const FAILED_RUN = {
  'POST /api/backup/run': () => sse([
    'Running scripts/backup.sh in a helper container...',
    '=== Backup FAILED ===',
    "✗ Backup failed (exit 1); see the run's MANIFEST.txt",
  ]),
};

async function startBackup(overrides, { confirm = true } = {}) {
  const native = vi.spyOn(window, 'confirm');
  const view = await renderPage('/operations', { overrides });
  const { container, api } = view;
  await act(async () => { fireEvent.click(within(container).getByRole('tab', { name: /Maintenance/ })); });
  await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Start Backup' })); });
  await settle(api);
  const asked = await confirmIfAsked(api, { yes: confirm });
  expect(native).not.toHaveBeenCalled();
  return { ...view, asked, banner: container.querySelector('.backup-run .notice-banner') };
}

describe('Start Backup result (Operations)', () => {
  it('says "completed with N skipped" and lists them when the run skipped items', async () => {
    const { banner, api, asked } = await startBackup();   // the mock's latest run skipped two sources
    expect(asked).toBe('Run a backup now?');
    expect(api.callsTo('/api/backup/run', 'POST')).toHaveLength(1);
    expect(banner.className).toMatch(/\bwarn\b/);
    const text = pageText(banner);
    expect(text).toMatch(/Backup completed with 2 skipped/);
    expect(text).toMatch(/langfuse-clickhouse \(container not running\)/);
    expect(text).not.toMatch(/^Backup complete\./);
    expect(api.callsTo('/api/backup/history')[0].query).toBe('?n=10');
  });

  it('says "Backup complete" for a clean run', async () => {
    const { banner } = await startBackup({
      'GET /api/backup/history': () => ({ backups: [{ id: '20261129-100000', status: 'success', failed: [], skipped: [] }] }),
    });
    expect(banner.className).not.toMatch(/warn|fail/);
    expect(pageText(banner)).toMatch(/^Backup complete\./);
  });

  it('describes the run that just ended, not a clean run dated in the future on top', async () => {
    const ahead = { id: '20270301-060000', status: 'success', failed: [], skipped: [], future_dated: true };
    const now = { id: '20261129-100000', status: 'success', failed: [], skipped: ['dify volumes (not present)'], future_dated: false };
    const { banner, api } = await startBackup({
      'GET /api/backup/history': (r) => ({ backups: [ahead, now].slice(0, Number(r.query.get('n'))) }),
    });
    expect(api.callsTo('/api/backup/history')[0].query).toBe('?n=10');
    expect(banner.className).toMatch(/\bwarn\b/);
    expect(pageText(banner)).toMatch(/Backup completed with 1 skipped/);
    expect(pageText(banner)).toMatch(/dify volumes \(not present\)/);
  });

  it('looks through every listed run when the first ten are all dated in the future', async () => {
    const ahead = Array.from({ length: 10 }, (_, i) => (
      { id: `2027030${i}-060000`, status: 'success', failed: [], skipped: [], future_dated: true }));
    const now = { id: '20261129-100000', status: 'fail', failed: ['postgres dump'], skipped: [], future_dated: false };
    const { banner, api } = await startBackup({
      'GET /api/backup/history': (r) => ({ backups: [...ahead, now].slice(0, Number(r.query.get('n'))) }),
    });
    expect(api.callsTo('/api/backup/history').slice(0, 2).map((c) => c.query)).toEqual(['?n=10', '?n=1000']);
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/postgres dump/);
  });

  it('does not claim a clean success when the run cannot be read', async () => {
    const { banner } = await startBackup({ 'GET /api/backup/history': () => reply(500, { detail: 'boom' }) });
    expect(banner.className).toMatch(/\bwarn\b/);
    expect(pageText(banner)).toMatch(/could not be read/);
  });

  it('shows a failed run as failed, with the log kept', async () => {
    const { banner, container } = await startBackup(FAILED_RUN);
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/Backup failed \(exit 1\)/);
    expect(container.querySelector('.backup-run-log').textContent).toMatch(/=== Backup FAILED ===/);
  });

  it('shows a refused start (409) as not started', async () => {
    const { banner } = await startBackup({ 'POST /api/backup/run': () => reply(409, { detail: 'A backup is already running' }) });
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/Backup not started: A backup is already running/);
  });

  it('does nothing when the confirmation is declined', async () => {
    const { api, banner } = await startBackup(undefined, { confirm: false });
    expect(api.callsTo('/api/backup/run')).toHaveLength(0);
    expect(banner).toBeNull();
  });
});

describe('Run Backup Now (Settings > Backups)', () => {
  async function run(overrides) {
    const { container, api } = await renderPage('/settings', { overrides });
    const section = container.querySelector('.backups-section');
    await act(async () => { fireEvent.click(within(section).getByRole('button', { name: 'Run Backup Now' })); });
    await settle(api);
    await confirmIfAsked(api);
    return { section, api };
  }

  it('keeps the log and a failure banner after a failed run (it used to vanish)', async () => {
    const { section } = await run(FAILED_RUN);
    const banner = section.querySelector('.backup-run .notice-banner');
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/Backup failed \(exit 1\)/);
    expect(section.querySelector('.backup-run-log').textContent).toMatch(/=== Backup FAILED ===/);
  });

  it('reloads the history after the run', async () => {
    const { api } = await run();
    expect(api.callsTo('/api/backup/history').length).toBeGreaterThanOrEqual(3); // load, result, reload
  });

  it('has no "Browse" link that leads back to the dashboard', async () => {
    const { container } = await renderPage('/settings');
    expect(container.querySelector('.backups-section a[href="#"]')).toBeNull();
  });

  it('says the history could not be read instead of "No backups yet"', async () => {
    const { container } = await renderPage('/settings', {
      overrides: { 'GET /api/backup/history': () => reply(500, { detail: 'backup root unreadable' }) },
    });
    const text = pageText(container.querySelector('.backups-section'));
    expect(text).not.toMatch(/No backups yet/);
    expect(text).toMatch(/backup root unreadable/);
  });

  it('follows a backup that is already running on the server when the page opens', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'GET /api/backup/job': () => ({ job: { status: 'running', result: null, log: [], lines: 3 } }),
        'GET /api/backup/job/stream': () => sse(['Running scripts/backup.sh in a helper container...', '✓ Backup complete']),
      },
    });
    await settle(api);
    expect(api.callsTo('/api/backup/job/stream')).toHaveLength(1);
    expect(api.callsTo('/api/backup/run')).toHaveLength(0);
    expect(container.querySelector('.backups-section .backup-run .notice-banner')).not.toBeNull();
  });
});

describe('Run Backup Now (Resources > Storage)', () => {
  it('asks first and shows the failure instead of an alert', async () => {
    const native = vi.spyOn(window, 'confirm');
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: FAILED_RUN });
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Run Backup Now' })); });
    await settle(api);
    expect(await confirmIfAsked(api)).toBe('Run a backup now?');
    expect(native).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
    const banner = container.querySelector('.backup-run .notice-banner');
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/Backup failed \(exit 1\)/);
  });
});
