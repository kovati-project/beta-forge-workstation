// The Loadout page lists the scheduled loadout switches (GET /schedule), read only.
import { act, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { createMockApi, error } from '../../tools/mock-api/index.js';

const ROUTE = 'GET /schedule';

afterEach(() => { vi.useRealTimers(); });

const entry = (over) => ({ id: 'e', profile: 'inference-4gpu', time: '07:00', days: null, enabled: true, ...over });
const RAN = Date.UTC(2026, 10, 27, 6, 0) / 1000;
const shown = (seconds) => new Date(seconds * 1000).toLocaleString();
const table = (view) => view.queryByRole('table', { name: 'Scheduled switches' });
const cells = (view) => within(table(view)).getAllByRole('row').slice(1)
  .map((row) => within(row).getAllByRole('cell').map((c) => c.textContent));
const show = (entries, options = {}) => renderPage('/loadout', {
  ...options,
  overrides: { [ROUTE]: () => ({ schedule: entries, timezone: 'CET (UTC+01:00)' }), ...options.overrides },
});
const column = async (entries, index) => cells(await show(entries)).map((row) => row[index]);
const advance = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};
const nextPoll = (api) => advance(api, 30100);
// fakePollTimers, with the date faked too and set to `now`.
const fakeClock = (now) => {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'],
    shouldAdvanceTime: true,
  });
  vi.setSystemTime(now);
};

describe('scheduled switches', () => {
  it('has headed columns, the time zone and no buttons', async () => {
    const view = await show([entry()]);
    expect(within(table(view)).getAllByRole('columnheader').map((c) => c.textContent))
      .toEqual(['Loadout', 'Time', 'Days', 'Last result', 'Last missed run']);
    expect(cells(view)).toEqual([['inference-4gpu', '07:00', 'Every day', 'Not run yet', 'None recorded']]);
    expect(pageText(view.container)).toContain('Times of day are in CET (UTC+01:00)');
    expect(within(table(view)).queryAllByRole('button')).toEqual([]);
  });

  it('names the days, Monday being 0', async () => {
    const days = [[0, 4], [6], [], [0, 1, 2, 3, 4, 5, 6]];
    expect(await column(days.map((list, i) => entry({ id: `${i}`, days: list })), 2))
      .toEqual(['Mon, Fri', 'Sun', 'Every day', 'Every day']);
  });

  it('says how the last run ended: switched, refused, failed, running or unknown', async () => {
    const ran = (id, last_status, last_error = null) => entry({ id, last_status, last_error, last_run: RAN });
    expect(await column([
      ran('a', 'fired'),
      ran('b', 'failed', 'refused: not enough VRAM'),
      ran('c', 'failed', "unknown profile 'x'"),
      ran('d', 'running'),
      entry({ id: 'e', last_run: RAN }),
    ], 3)).toEqual([
      `Switched${shown(RAN)}`,
      `Refused${shown(RAN)}not enough VRAM`,
      `Failed${shown(RAN)}unknown profile 'x'`,
      `Switching${shown(RAN)}`,
      `Result not recorded${shown(RAN)}`,
    ]);
  });

  it('shows the last missed run, and how many were missed with it', async () => {
    expect(await column([
      entry({ id: 'a', last_missed: RAN, missed_count: 1 }),
      entry({ id: 'b', last_missed: RAN, missed_count: 3 }),
    ], 4)).toEqual([shown(RAN), `3 runs, the latest ${shown(RAN)}`]);
  });

  it('marks an entry that is off', async () => {
    expect(await column([entry({ id: 'a', enabled: false }), entry({ id: 'b', enabled: undefined })], 0))
      .toEqual(['inference-4gpuOff: does not run', 'inference-4gpu']);
  });

  it('marks a loadout that does not exist', async () => {
    expect(await column([entry({ profile: 'gone' })], 0))
      .toEqual(['goneUnknown loadout: there is none with this name']);
  });

  it('calls no loadout unknown while the loadouts cannot be read', async () => {
    fakePollTimers();
    let fail = false;
    const view = await show([entry({ profile: 'gone' })], {
      overrides: { 'GET /loadouts': () => (fail ? error(503, 'no loadouts') : {}) },
    });
    expect(cells(view)[0][0]).toBe('goneUnknown loadout: there is none with this name');
    fail = true;
    await advance(view.api, 60100);
    expect(cells(view)[0][0]).toBe('gone');
  });

  it('shows a last error that is not text instead of failing', async () => {
    expect(await column([entry({ last_status: 'failed', last_error: { code: 7 } })], 3))
      .toEqual(['Failed{"code":7}']);
  });

  it('gives up on a read with no answer', async () => {
    fakePollTimers();
    const api = createMockApi();
    const answered = api.fetch;
    let hang = false;
    api.fetch = (url, init) => (hang && url === '/schedule'
      ? new Promise((_, reject) => {
        init?.signal?.addEventListener('abort', () => reject(init.signal.reason));
      })
      : answered(url, init));
    const view = await renderPage('/loadout', { api });
    hang = true;
    await advance(view.api, 30100); // the next read starts
    await advance(view.api, 15100);
    expect(pageText(view.container)).toContain('no answer within 15 seconds');
  });

  it('dates the last list once it was not read today', async () => {
    const read = new Date(2026, 10, 27, 23, 59, 45);
    fakeClock(read);
    let fail = false;
    const view = await renderPage('/loadout', {
      overrides: { [ROUTE]: () => (fail ? error(503, 'damaged') : { schedule: [entry()], timezone: 'UTC' }) },
    });
    fail = true;
    await nextPoll(view.api);
    expect(pageText(view.container)).toContain(`Showing the list read at ${read.toLocaleDateString()}`);
  });

  it('is one line with nothing scheduled', async () => {
    const view = await show([]);
    expect(pageText(view.container)).toContain('No loadout switches are scheduled.');
    expect(table(view)).toBeNull();
    expect(pageText(view.container)).not.toContain('Times of day');
  });

  it('says why an unreadable schedule file is not listed, not that there is none', async () => {
    const view = await renderPage('/loadout', { overrides: { [ROUTE]: () => error(503, d.SCHEDULE_UNREADABLE) } });
    expect(pageText(view.container)).toContain(`Unavailable: scheduled switches${d.SCHEDULE_UNREADABLE}`);
    expect(pageText(view.container)).not.toContain('No loadout switches are scheduled');
    expect(table(view)).toBeNull();
  });

  it('does not take an answer without a list for an empty schedule', async () => {
    const view = await renderPage('/loadout', { overrides: { [ROUTE]: () => ({}) } });
    expect(pageText(view.container)).toContain('the answer is not a schedule');
    expect(pageText(view.container)).not.toContain('No loadout switches are scheduled');
  });

  it('keeps the last list when a later read fails, says so, and drops the note once one works', async () => {
    fakeClock(new Date(2026, 10, 27, 12, 0));
    let fail = false;
    const view = await renderPage('/loadout', {
      overrides: { [ROUTE]: () => (fail ? error(503, 'the file is damaged') : { schedule: [entry()], timezone: 'UTC' }) },
    });
    fail = true;
    await nextPoll(view.api);
    expect(cells(view)).toHaveLength(1);
    expect(pageText(view.container)).toMatch(/Unavailable: scheduled switchesthe file is damaged\. Showing the list read at /);
    expect(pageText(view.container)).not.toContain(`read at ${new Date().toLocaleDateString()}`);
    fail = false;
    await nextPoll(view.api);
    expect(pageText(view.container)).not.toContain('the file is damaged');
  });

  it('lists what the mock API has', async () => {
    const view = await renderPage('/loadout');
    expect(cells(view).map((row) => row[0])).toEqual([
      'inference-4gpu', 'image-studio', 'my-coder-pair', 'inference-pair-a',
      'old-experimentUnknown loadout: there is none with this nameOff: does not run',
    ]);
  });
});
