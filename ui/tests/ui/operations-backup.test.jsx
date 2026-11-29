// Operations > Maintenance > Start Backup: the result says what the run did, skips included.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

async function startBackup(overrides) {
  const view = await renderPage('/operations', { overrides });
  const { container, api } = view;
  await act(async () => { fireEvent.click(within(container).getByRole('button', { name: /Maintenance/ })); });
  await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Start Backup' })); });
  await settle(api);
  return { ...view, banner: container.querySelector('.notice-banner') };
}

describe('Start Backup result', () => {
  it('says "completed with N skipped" and lists them when the run skipped items', async () => {
    const { banner, api } = await startBackup();   // the mock's latest run skipped two sources
    expect(banner.className).toMatch(/\bwarn\b/);
    const text = pageText(banner);
    expect(text).toMatch(/Backup completed with 2 skipped/);
    expect(text).toMatch(/langfuse-clickhouse \(container not running\)/);
    expect(text).not.toMatch(/^Backup complete\./);
    expect(api.callsTo('/api/backup/history')[0].query).toBe('?n=1');
  });

  it('says "Backup complete" for a clean run', async () => {
    const { banner } = await startBackup({
      'GET /api/backup/history': () => ({ backups: [{ id: '20261129-100000', status: 'success', failed: [], skipped: [] }] }),
    });
    expect(banner.className).not.toMatch(/warn|fail/);
    expect(pageText(banner)).toMatch(/^Backup complete\./);
  });

  it('does not claim a clean success when the run cannot be read', async () => {
    const { banner } = await startBackup({ 'GET /api/backup/history': () => reply(500, { detail: 'boom' }) });
    expect(banner.className).toMatch(/\bwarn\b/);
    expect(pageText(banner)).toMatch(/could not be read/);
  });

  it('shows a failed run as failed', async () => {
    const { banner } = await startBackup({
      'GET /api/backup/history': () => ({ backups: [{ id: 'x', status: 'fail', failed: ['open-webui'], skipped: [] }] }),
    });
    expect(banner.className).toMatch(/\bfail\b/);
    expect(pageText(banner)).toMatch(/failures:.*open-webui/);
  });
});
