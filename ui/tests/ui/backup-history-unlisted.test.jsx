// When the backup folder is missing or cannot be listed, GET /api/backup/history answers
// 503 with the same fixed message as GET /api/backup/config's runs_error. The history
// tables say that, not "No backups yet", and Run Backup still says how its run went.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const MISSING = 'The backup folder does not exist, so no backups can be listed. '
  + 'The details are in the loadout-manager log.';

const unlisted = {
  'GET /api/backup/config': () => ({ ...d.backupConfig(), last_backup: null, runs_error: MISSING }),
  'GET /api/backup/history': () => reply(503, { detail: { message: MISSING } }),
};
// An API from before the 503: the config says why, the history is just empty.
const olderApi = { ...unlisted, 'GET /api/backup/history': () => ({ backups: [] }) };

async function settings(overrides) {
  const view = await renderPage('/settings', { overrides });
  const section = view.container.querySelector('.backups-section');
  const table = () => pageText(section.querySelector('.history-table tbody'));
  return { ...view, section, table };
}

async function click(api, el) {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
}

describe('Settings > Backups history when the folder cannot be listed', () => {
  it('shows why in the table, not "No backups yet"', async () => {
    const t = await settings(unlisted);
    expect(t.table()).toBe(`Unavailable: backup history${MISSING}`);
    expect(pageText(t.section)).not.toMatch(/No backups yet/);
    expect(t.api.callsTo('/api/backup/history')[0].query).toBe('?n=11');
  });

  it('shows why with an older API that answers an empty list', async () => {
    const t = await settings(olderApi);
    expect(t.table()).toBe(`Unavailable: backup history${MISSING}`);
    expect(pageText(t.section)).not.toMatch(/No backups yet/);
  });

  it('still says "No backups yet" when the folder is there and empty', async () => {
    const t = await settings({
      'GET /api/backup/config': () => ({ ...d.backupConfig(), last_backup: null, runs_error: null }),
      'GET /api/backup/history': () => ({ backups: [] }),
    });
    expect(t.table()).toBe('No backups yet');
  });

  it('Run Backup still says its run could not be read when the history errors', async () => {
    const t = await settings(unlisted);
    await click(t.api, within(t.section).getByRole('button', { name: 'Run Backup Now' }));
    await click(t.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }));
    expect(t.api.callsTo('/api/backup/run', 'POST')).toHaveLength(1);
    const banner = t.section.querySelector('.backup-run .notice-banner');
    expect(banner.className).toMatch(/\bwarn\b/);
    expect(pageText(banner)).toMatch(/could not be read/);
    expect(t.table()).toBe(`Unavailable: backup history${MISSING}`);
  });
});

describe('Storage > Backup History when the folder cannot be listed', () => {
  const history = (container) => pageText([...container.querySelectorAll('.storage-section')]
    .find((s) => s.querySelector('h3')?.textContent === 'Backup History'));

  it('shows the API message, not "No backups"', async () => {
    const { container } = await renderPage('/resources?tab=storage', { overrides: unlisted });
    expect(history(container)).toBe(`Backup HistoryUnavailable: backup history${MISSING}`);
  });

  it('shows why with an older API that answers an empty list', async () => {
    const { container } = await renderPage('/resources?tab=storage', { overrides: olderApi });
    expect(history(container)).toBe(`Backup HistoryUnavailable: backup history${MISSING}`);
  });
});
