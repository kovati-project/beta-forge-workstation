// Monitor > Alerts: times, durations, severity colours and the history refresh.
import { act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const ROUTE = 'GET /api/alerts/history';
const HISTORY = '/api/alerts/history';

afterEach(() => {
  vi.useRealTimers();
  delete document.visibilityState;
});

const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const setVisibility = (value) => act(async () => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
  document.dispatchEvent(new Event('visibilitychange'));
});

const record = (over) => ({ ...d.alertHistory().alerts[0], ...over });
const rows = (container, table) => [...container.querySelectorAll(`${table} tbody tr`)]
  .map((tr) => [...tr.cells]);
const historyRows = (container) => rows(container, '.alerts-table');
const readHistory = (api) => api.calls.filter((c) => c.path === HISTORY).length;
const announced = (container) => [...container.querySelectorAll('[role="status"]')]
  .map((el) => el.textContent).filter((t) => t.includes('alert history'));

describe('alert history', () => {
  it('shows how long a resolved alert lasted, 0 included, and which one is still firing', async () => {
    const alerts = [
      record({ id: 'a', duration: 0 }),
      record({ id: 'b', status: 'firing', resolved_at: null, duration: null,
        fired_at: new Date(Date.now() - 2 * 3600e3 - 60e3).toISOString() }),
      record({ id: 'c', duration: 1320 }),
    ];
    const { container } = await renderPage('/monitor/alerts', { overrides: { [ROUTE]: () => ({ alerts }) } });
    expect(historyRows(container).map((r) => r[3].textContent)).toEqual(['0s', expect.stringMatching(/^firing \(2h\)Last seen /), '22m']);
  });

  it('shows local times, a dash for a missing or unreadable one, and the whole description', async () => {
    const at = '2026-11-28T21:10:00Z';
    const long = `${'the disk is nearly full '.repeat(6)}END`;
    const active = d.alerts()[0];
    const { container } = await renderPage('/monitor/alerts', {
      overrides: {
        [ROUTE]: () => ({ alerts: [
          record({ id: 'a', fired_at: at, description: long }),
          record({ id: 'b', fired_at: null }),
          record({ id: 'c', fired_at: 'not a time' }),
        ] }),
        'GET /api/alerts': () => [{ ...active, starts_at: at }, { ...active, starts_at: '' },
          { ...active, starts_at: 'not a time' }],
      },
    });
    const shown = [new Date(at).toLocaleString(), '—', '—'];
    expect(historyRows(container).map((r) => r[2].textContent)).toEqual(shown);
    expect(rows(container, '.active-alerts-table').map((r) => r[2].textContent)).toEqual(shown);
    expect(historyRows(container)[0][4].textContent).toBe(long);
  });

  it('colours severities the same in both tables, an unknown one gray', async () => {
    const severities = ['critical', 'crit', 'warning', 'warn', 'info', 'page', ' Critical '];
    const variants = ['red', 'red', 'amber', 'amber', 'cyan', 'gray', 'red'];
    const { container } = await renderPage('/monitor/alerts', {
      overrides: {
        [ROUTE]: () => ({ alerts: severities.map((severity) => record({ id: severity, severity })) }),
        'GET /api/alerts': () => severities.map((severity) => ({ ...d.alerts()[0], severity })),
      },
    });
    const tags = (table) => rows(container, table).map((r) => r[1].querySelector('.tag').className);
    const expected = variants.map((v) => `tag tag-${v}`);
    expect(tags('.alerts-table')).toEqual(expected);
    expect(tags('.active-alerts-table')).toEqual(expected);
  });

  it('is read again while shown, not while the tab is hidden', async () => {
    fakePollTimers();
    let name = 'FirstAlert';
    const { api, container } = await renderPage('/monitor/alerts', {
      overrides: { [ROUTE]: () => ({ alerts: [record({ name })] }) },
    });
    name = 'LaterAlert';
    await advance(30000);
    await settle(api);
    expect(historyRows(container)[0][0].textContent).toBe('LaterAlert');
    const before = readHistory(api);
    await setVisibility('hidden');
    await advance(120000);
    expect(readHistory(api)).toBe(before);
    await setVisibility('visible');
    await settle(api);
    expect(readHistory(api)).toBe(before + 1);
  });

  it('keeps the rows and announces it when a refresh fails, until one works again', async () => {
    fakePollTimers();
    let down = false;
    const { api, container } = await renderPage('/monitor/alerts', {
      overrides: { [ROUTE]: () => (down ? reply(503, { detail: 'history file unreadable' }) : d.alertHistory()) },
    });
    expect(announced(container)).toEqual([]);
    down = true;
    await advance(30000);
    await settle(api);
    expect(historyRows(container)).toHaveLength(2);
    expect(announced(container)).toHaveLength(1);
    expect(announced(container)[0]).toContain('history file unreadable. Showing the list read at');
    down = false;
    await advance(30000);
    await settle(api);
    expect(announced(container)).toEqual([]);
  });

  it('says why, as page content, when it was never read', async () => {
    const { container } = await renderPage('/monitor/alerts', {
      overrides: { [ROUTE]: () => reply(503, { detail: 'history file unreadable' }) },
    });
    expect(container.textContent).toContain('history file unreadable');
    expect(container.querySelector('.alerts-table')).toBeNull();
    expect(announced(container)).toEqual([]);
  });
});
