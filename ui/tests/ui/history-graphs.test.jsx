// The history graphs when something is missing: a failed refresh, one failed query,
// a series that stopped, and more series than there are line colours.
import { act, cleanup, fireEvent, render } from '@testing-library/react';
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
    const state = {
      down: false, asked: 0, answer: () => d.gpuHistory('1h', Date.now()), host: () => d.systemHistory('1h', Date.now()),
    };
    const { container, api } = await renderPage('/monitor', { overrides: {
      'GET /api/metrics/gpu/history': () => {
        state.asked += 1;
        return state.down ? { available: false, reason: 'Prometheus is unreachable (ConnectError)' } : state.answer();
      },
      'GET /api/metrics/system/history': () => state.host(),
    } });
    const group = container.querySelector('.rh-group');
    const said = () => [...container.querySelectorAll('.rh [role="status"], .rh [role="alert"]')]
      .map((el) => el.textContent).filter(Boolean);
    return { state, api, container, group, said, graphs: () => group.querySelectorAll('.hc-svg').length };
  };
  const failing = (body, ...keys) => {
    keys.forEach((k) => Object.assign(body.metrics[k], { series: {}, error: 'Prometheus timed out' }));
    return body;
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
    expect(group.querySelector('.hc-legend-value').textContent).toContain(`(${shownAt})`);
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
    state.answer = () => failing(d.gpuHistory('1h', Date.now()), 'temperature');
    await later(api, 60000);
    expect(graphs()).toBe(3);
    expect(group.querySelector('.hc-empty').textContent).toBe('Could not be read: Prometheus timed out');
    expect(group.textContent).not.toContain('Unavailable');
    state.answer = () => d.gpuHistory('1h', Date.now());
    await later(api, 10000);
    expect(graphs()).toBe(4);
  });

  it('names the graphs that failed, once, in a region that was there before', async () => {
    const { state, api, group, said } = await monitor();
    const regions = [...group.querySelectorAll('[role="status"]')];
    expect(said()).toEqual([]);
    state.answer = () => failing(d.gpuHistory('1h', Date.now()), 'temperature', 'power');
    await later(api, 60000);
    expect(said()).toEqual(['GPU history could not be read for: '
      + 'GPU temperature (Prometheus timed out), GPU power draw (Prometheus timed out)']);
    expect([...group.querySelectorAll('[role="status"]')]).toEqual(regions);
    state.answer = () => d.gpuHistory('1h', Date.now());
    await later(api, 10000);
    expect(said()).toEqual([]);
  });

  it('names them after another range was picked too', async () => {
    const { state, api, container, said } = await monitor();
    state.answer = () => failing(d.gpuHistory('4h', Date.now()), 'temperature');
    fireEvent.click([...container.querySelectorAll('.rh-range-btn')].find((b) => b.textContent === '4h'));
    await later(api, 100);
    expect(said()).toEqual(['GPU history could not be read for: GPU temperature (Prometheus timed out)']);
  });

  it('is tried again early in a group that always lacks a graph', async () => {
    const { state, api, said } = await monitor();
    const lacking = () => failing(d.systemHistory('1h', Date.now()), 'storage');
    state.host = lacking;
    await later(api, 60000);
    await later(api, 10000);
    state.down = true;
    state.host = () => ({ available: false, reason: 'Prometheus is unreachable (ConnectError)' });
    await later(api, 50000);
    state.down = false;
    state.host = lacking;
    await later(api, 10000);
    expect(said()).toEqual(['Host history could not be read for: Storage used (Prometheus timed out)']);
  });

  it('is not tried again early once another range was picked or the page is left', async () => {
    const { state, api, container } = await monitor();
    state.down = true;
    await later(api, 60000);
    fireEvent.click([...container.querySelectorAll('.rh-range-btn')].find((b) => b.textContent === '4h'));
    await later(api, 100);
    let before = state.asked;
    await later(api, 15000);
    expect(state.asked).toBe(before);
    state.down = false;
    await later(api, 45000);
    state.down = true;
    await later(api, 60000);
    before = state.asked;
    cleanup();
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(state.asked).toBe(before);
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
