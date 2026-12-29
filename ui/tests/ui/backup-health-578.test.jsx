// #578: Settings > Backups says when the backups failed, are overdue or left nothing to read.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const HOUR = 3600;
const config = (health) => ({ ...d.backupConfig(), health: d.backupHealth(health) });

async function open(overrides) {
  const view = await renderPage('/settings', { overrides });
  const section = view.container.querySelector('.backups-section');
  // the region is there whether or not it has anything to say
  const region = () => section.querySelector(':scope > [role="status"]');
  return { ...view, section, region };
}

describe('Settings > Backups: failed or overdue (#578)', () => {
  it('says nothing when the backups are fine, with an empty live region', async () => {
    const t = await open();
    expect(t.region().textContent).toBe('');
    expect(t.region().className).toBe('live-empty');
  });

  it('a failed and overdue backup is shown in a status region, not an alert', async () => {
    const t = await open({
      'GET /api/backup/config': () => config({
        failed: true, overdue: true, last_run_age_seconds: 5 * HOUR, last_success_age_seconds: 29 * HOUR,
      }),
    });
    expect(t.region().textContent).toMatch(/Backup failed\. The last finished run, 5 hours ago/);
    expect(t.region().textContent).toMatch(/Backup overdue\. The last successful run was 29 hours ago/);
    expect(within(t.section).queryByRole('alert')).toBeNull();
  });

  it('no backup data is shown as such', async () => {
    const t = await open({ 'GET /api/backup/config': () => d.backupConfigNoTimer() });
    expect(t.region().textContent).toMatch(/No backup data\./);
  });

  it('a successful run clears it, in the region that was already there', async () => {
    let health = { failed: true };
    const t = await open({
      'GET /api/backup/config': () => config(health),
      'POST /api/backup/run': () => { health = {}; return sse(['✓ Backup complete']); },
    });
    const before = t.region();
    expect(before.textContent).toMatch(/Backup failed/);
    for (const click of [
      () => within(t.section).getByRole('button', { name: 'Run Backup Now' }),
      () => within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }),
    ]) {
      await act(async () => { fireEvent.click(click()); });
      await settle(t.api);
    }
    expect(t.region()).toBe(before);
    expect(before.textContent).toBe('');
  });

  it('a backup folder that cannot be listed is said, with the timer still shown', async () => {
    const message = 'The backup folder cannot be read, so no backups can be listed. '
      + 'The details are in the loadout-manager log.';
    const t = await open({
      'GET /api/backup/config': () => ({
        ...d.backupConfigNoTimer(), timer: 'active', timer_enabled: 'enabled', runs_error: message,
      }),
    });
    expect(t.region().textContent).toBe(`Backups cannot be listed. ${message}`);
    expect(t.region().textContent).not.toMatch(/No backup data/);
    expect(t.section.textContent).toMatch(/Last backup:\s*Unknown/);
    expect(t.section.textContent).toMatch(/timer active \(enabled\)/);
    expect(within(t.section).queryByRole('alert')).toBeNull();
  });
});
