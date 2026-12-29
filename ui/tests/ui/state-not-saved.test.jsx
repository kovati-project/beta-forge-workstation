// The loadout manager could not save which loadout is running (/status
// state_not_saved): a restart would bring back the one saved before, so every
// page says so until a save works.
import { act } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { status } from '../../tools/mock-api/data.js';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';

const REASON = 'The disk is full; free some space on the host';
const withReason = { 'GET /status': () => ({ ...status(), state_not_saved: REASON }) };
const banner = () => document.querySelector('.state-not-saved-banner');

describe('the unsaved loadout banner', () => {
  it.each(['/dashboard', '/loadout', '/tools', '/operations', '/settings', '/resources'])(
    'is on %s', async (route) => {
      await renderPage(route, { overrides: withReason });
      expect(banner().getAttribute('role')).toBe('status');
      expect(banner().querySelector('strong').textContent).toBe('The active loadout could not be saved.');
      expect([...banner().querySelectorAll('p')].map((p) => p.textContent)).toEqual([
        'After a restart, the loadout saved before comes back, not the current one.',
        `${REASON}. Saving is tried again about every 30 seconds, and this notice goes away once it works.`,
      ]);
    });

  it('is in the setup wizard too', async () => {
    await renderPage('/setup', {
      overrides: {
        ...withReason,
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
      },
    });
    expect(pageText(banner())).toContain(REASON);
  });

  it('is not there while saving works, nor with a manager that sends no such field', async () => {
    await renderPage('/dashboard');
    expect(banner()).toBeNull();
    const older = status();
    delete older.state_not_saved;
    await renderPage('/dashboard', { overrides: { 'GET /status': () => older } });
    expect(banner()).toBeNull();
  });

  it('goes into a status region that was there, and leaves once a save worked', async () => {
    fakePollTimers();
    let reason = null;
    const { api, container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...status(), state_not_saved: reason }) },
    });
    const region = container.querySelectorAll('main > [role="status"]')[1];
    expect(region.textContent).toBe('');

    reason = REASON;
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(api);
    expect(region.textContent).toContain(REASON);

    reason = null;
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(api);
    expect(region.textContent).toBe('');
    vi.useRealTimers();
  });
});

describe('the saved state that could not be read', () => {
  const NOT_READ = 'The state file could not be read; see the loadout-manager log on the host';
  const unread = (more) => ({ overrides: { 'GET /status': () => ({ ...status(), state_not_read: NOT_READ, ...more }) } });

  it('is said in the same place', async () => {
    await renderPage('/dashboard', unread());
    expect(banner().querySelector('strong').textContent).toBe('The saved loadout state could not be read.');
    expect(pageText(banner())).toContain(NOT_READ);
  });

  it('goes away once a loadout was saved', async () => {
    fakePollTimers();
    let notRead = NOT_READ;
    const { api } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...status(), state_not_read: notRead }) },
    });
    expect(pageText(banner())).toContain(NOT_READ);
    notRead = null;
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(api);
    expect(banner()).toBeNull();
    vi.useRealTimers();
  });

  it('gives way to a save that fails', async () => {
    await renderPage('/dashboard', unread({ state_not_saved: REASON }));
    expect(banner().querySelectorAll('strong')).toHaveLength(1);
    expect(pageText(banner())).toContain(REASON);
    expect(pageText(banner())).not.toContain(NOT_READ);
  });
});
