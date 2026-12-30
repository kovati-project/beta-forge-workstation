// The history graphs when something is missing: a failed refresh, one failed query,
// a series that stopped, and more series than there are line colours.
import { act, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { HistoryChart } from '../../src/components/HistoryChart';
import { formatTime } from '../../src/utils/historyChart';

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

const later = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};

describe('a refresh that fails', () => {
  // Counts the GPU requests; `state.down` makes them fail.
  const monitor = async () => {
    fakePollTimers();
    const state = { down: false, asked: 0, answer: () => d.gpuHistory('1h', Date.now()) };
    const { container, api } = await renderPage('/monitor', { overrides: {
      'GET /api/metrics/gpu/history': () => {
        state.asked += 1;
        return state.down ? { available: false, reason: 'Prometheus is unreachable (ConnectError)' } : state.answer();
      },
    } });
    const group = container.querySelector('.rh-group');
    return { state, api, group, graphs: () => group.querySelectorAll('.hc-svg').length };
  };

  it('keeps the graphs, says so, and tries again after 10 seconds', async () => {
    const { state, api, group, graphs } = await monitor();
    expect(graphs()).toBe(4);
    const shownAt = formatTime(Math.floor(Date.now() / 1000));
    state.down = true;
    await later(api, 60000);
    expect(graphs()).toBe(4);
    expect(group.textContent).toContain('Unavailable: gpu history');
    expect(group.textContent).toContain('Prometheus is unreachable');
    expect(group.textContent).toContain(`The graphs show the last answer, from ${shownAt}.`);
    expect(group.querySelector('.hc-svg').getAttribute('aria-label')).not.toMatch(/ now /);
    state.down = false;
    await later(api, 10000);
    expect(graphs()).toBe(4);
    expect(group.textContent).not.toMatch(/Unavailable|last answer/);
    expect(group.querySelector('.hc-svg').getAttribute('aria-label')).toMatch(/GPU 0 now /);
  });

  it('is tried again early once, then every minute', async () => {
    const { state, api } = await monitor();
    state.down = true;
    await later(api, 60000);
    const before = state.asked;
    await later(api, 10000);
    expect(state.asked).toBe(before + 1);
    await later(api, 49000);
    expect(state.asked).toBe(before + 1);
    await later(api, 1000);
    expect(state.asked).toBe(before + 2);
  });

  it('drops the graphs after 10 minutes', async () => {
    const { state, api, group, graphs } = await monitor();
    state.down = true;
    const real = Date.now();                // the fake timers leave the clock alone
    const clock = vi.spyOn(Date, 'now').mockReturnValue(real + 9.5 * 60000);
    await later(api, 60000);
    expect(graphs()).toBe(4);
    clock.mockReturnValue(real + 10.5 * 60000);
    await later(api, 60000);
    expect(graphs()).toBe(0);
    expect(group.textContent).toContain('Unavailable: gpu history');
    expect(group.textContent).not.toContain('last answer');
  });

  it('is tried again early too when only one query failed', async () => {
    const { state, api, group, graphs } = await monitor();
    state.answer = () => {
      const body = d.gpuHistory('1h', Date.now());
      Object.assign(body.metrics.temperature, { series: {}, error: 'Prometheus timed out' });
      return body;
    };
    await later(api, 60000);
    expect(graphs()).toBe(3);
    expect(group.querySelector('.hc-empty').textContent).toBe('Could not be read: Prometheus timed out');
    expect(group.textContent).not.toContain('Unavailable');
    state.answer = () => d.gpuHistory('1h', Date.now());
    await later(api, 10000);
    expect(graphs()).toBe(4);
  });
});

describe('the legend', () => {
  const END = 1798650000;
  const line = (last) => Array.from({ length: 10 }, (_, i) => [last - (9 - i) * 30, 97]);
  const chart = (metric) => render(
    <HistoryChart title="Load" metric={{ unit: '%', thresholds: [], ...metric }} start={END - 3600} end={END} step={30}
      labelFor={(k) => `GPU ${k}`} />,
  ).container;
  const items = (c) => [...c.querySelectorAll('.hc-legend-item')].map((el) => el.textContent);

  it('gives a series that stopped no current value', () => {
    const c = chart({ series: { 0: line(END), 1: line(END - 60), 2: line(END - 90) } });
    const at = formatTime(END - 90);
    expect(items(c)).toEqual(['GPU 097.0%', 'GPU 197.0%', `GPU 2— (last ${at})`]);
    expect(c.querySelector('svg').getAttribute('aria-label'))
      .toBe(`Load: GPU 0 now 97.0%, GPU 1 now 97.0%, GPU 2 no data since ${at}`);
  });

  it('names the series that are not drawn', () => {
    expect(chart({ series: { 0: line(END) }, not_shown: ['4', '5'] }).querySelector('.hc-legend').textContent)
      .toContain('Not drawn: GPU 4, GPU 5 (at most 4 lines)');
    expect(chart({ series: { 0: line(END) }, not_shown: [] }).textContent).not.toContain('Not drawn');
  });
});
