// A backend that takes a request and never answers it (or never finishes the
// answer) must not stop a poll, or leave old values on screen as current: the
// request is given up on, shown like any other failed one, and tried again.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { createSharedPoll, SKIPPED, startPoll } from '../../src/utils/poll.js';
import { createMockApi } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

// The mock API, with a switch that makes it hang. `headers`: not even a status
// line. `body`: a 200 whose body never ends. As with a real fetch, giving the
// signal up rejects the request, or the read of the body, with its reason.
function hangingApi(opts) {
  const api = createMockApi(opts);
  const answer = api.fetch;
  const held = [];          // { path, signal } of every request left unanswered
  let matches = () => false;
  let kind = 'headers';
  api.fetch = (input, init = {}) => {
    const { pathname } = new URL(String(input), 'http://localhost');
    if (!matches(pathname)) return answer(input, init);
    const { signal } = init;
    held.push({ path: pathname, signal });
    const givenUp = (reject) => signal?.addEventListener('abort', () => reject(signal.reason));
    if (kind === 'body') {
      const body = new ReadableStream({ start(c) { givenUp((reason) => c.error(reason)); } });
      return Promise.resolve(new Response(body, { status: 200 }));
    }
    return new Promise((_, reject) => givenUp(reject));
  };
  return {
    api,
    held,
    hang(what = () => true, as = 'headers') {
      matches = typeof what === 'function' ? what : (path) => what.includes(path);
      kind = as;
    },
    recover() { matches = () => false; },
    // Requests to `path` still waiting.
    open: (path) => held.filter((h) => h.path === path && !h.signal?.aborted).length,
  };
}

// A tick that waits for the backend, as the hooks do.
function backend() {
  const calls = [];
  const tick = vi.fn(({ signal, active }) => new Promise((resolve, reject) => {
    const call = { signal, active, resolve, error: null };
    calls.push(call);
    signal?.addEventListener('abort', () => { call.error = signal.reason; reject(signal.reason); });
  }));
  return { calls, tick };
}

describe('startPoll deadline', () => {
  it('gives up after 15 s with a plain reason, and polls on', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000);
    await vi.advanceTimersByTimeAsync(14999);
    expect(calls[0].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls[0].error.name).toBe('TimeoutError');
    expect(calls[0].error.message).toBe('no answer within 15 seconds');
    expect(calls[0].active()).toBe(true);        // so the tick reports it
    await vi.advanceTimersByTimeAsync(1000);
    expect(tick).toHaveBeenCalledTimes(2);
    poller.stop();
  });

  it('allows longer after each timeout, up to four times, and resets after a quick answer', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000);
    const reasons = [];
    for (const seconds of [15, 30, 60, 60]) {
      await vi.advanceTimersByTimeAsync(seconds * 1000);
      reasons.push(calls.at(-1).error?.message);
      await vi.advanceTimersByTimeAsync(1000);
    }
    expect(reasons).toEqual([15, 30, 60, 60].map((s) => `no answer within ${s} seconds`));
    expect(tick).toHaveBeenCalledTimes(5);
    calls.at(-1).resolve();
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(15000);
    expect(calls.at(-1).error.message).toBe('no answer within 15 seconds');
    poller.stop();
  });

  it('a round that asks nothing keeps the longer time', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    let skip = false;
    const poller = startPoll((poll) => (skip ? SKIPPED : tick(poll)), 1000);
    await vi.advanceTimersByTimeAsync(15000);        // timed out: 30 s from here on
    skip = true;
    await vi.advanceTimersByTimeAsync(5000);
    expect(poller.allowedMs()).toBe(30000);
    skip = false;
    await vi.advanceTimersByTimeAsync(1000 + 29999);
    expect(calls).toHaveLength(2);
    expect(calls[1].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls[1].error.message).toBe('no answer within 30 seconds');
    poller.stop();
  });

  it('gives a late timer more time only once', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000);
    vi.setSystemTime(Date.now() + 3600000);
    await vi.advanceTimersByTimeAsync(15000);
    expect(calls[0].signal.aborted).toBe(false);
    vi.setSystemTime(Date.now() + 3600000);          // late a second time
    await vi.advanceTimersByTimeAsync(15000);
    expect(calls[0].signal.aborted).toBe(true);
    poller.stop();
  });

  it('an endpoint that always takes 20 s fails once, then keeps working', async () => {
    vi.useFakeTimers();
    let ok = 0;
    let failed = 0;
    const poller = startPoll(({ signal }) => new Promise((resolve) => {
      const answer = setTimeout(() => { ok += 1; resolve(); }, 20000);
      signal?.addEventListener('abort', () => { clearTimeout(answer); failed += 1; resolve(); });
    }), 1000);
    await vi.advanceTimersByTimeAsync(200000);
    expect(failed).toBe(1);
    expect(ok).toBeGreaterThanOrEqual(7);
    poller.stop();
  });

  it('honours a longer limit', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000, { timeoutMs: 30000 });
    await vi.advanceTimersByTimeAsync(29999);
    expect(calls[0].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls[0].error.message).toBe('no answer within 30 seconds');
    poller.stop();
  });

  it('stop() aborts the request in flight and leaves no timer', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000);
    poller.stop();
    expect(calls[0].signal.aborted).toBe(true);
    expect(calls[0].error.name).toBe('AbortError');    // not a timeout
    expect(calls[0].active()).toBe(false);
    await vi.advanceTimersByTimeAsync(0);
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(100000);
    expect(tick).toHaveBeenCalledTimes(1);
  });

  it('after a sleep, the request gets its time once more before it counts as failed', async () => {
    vi.useFakeTimers();
    const { calls, tick } = backend();
    const poller = startPoll(tick, 1000);
    await vi.advanceTimersByTimeAsync(1000);
    vi.setSystemTime(Date.now() + 3600000);          // the clock moved, the timer did not
    await vi.advanceTimersByTimeAsync(14000);        // now it fires, an hour late
    expect(calls[0].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(15000);
    expect(calls[0].error.message).toBe('no answer within 15 seconds');
    poller.stop();
  });

  it('a shared poll keeps its data, says why, and goes on', async () => {
    vi.useFakeTimers();
    let hang = false;
    const load = vi.fn(({ signal } = {}) => (hang
      ? new Promise((_, reject) => signal?.addEventListener('abort', () => reject(signal.reason)))
      : Promise.resolve({ n: load.mock.calls.length })));
    const shared = createSharedPoll(load, 1000);
    const stop = shared.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(shared.getSnapshot()).toEqual({ data: { n: 1 }, error: null });
    hang = true;
    await vi.advanceTimersByTimeAsync(16000);
    expect(shared.getSnapshot()).toEqual({ data: { n: 1 }, error: 'no answer within 15 seconds' });
    hang = false;
    await vi.advanceTimersByTimeAsync(1000);
    expect(shared.getSnapshot().error).toBeNull();
    stop();
  });
});

// `route` rendered and quiet, with the requests in `hang` never answered.
async function open(route, { hang, as, overrides } = {}) {
  fakePollTimers();
  const server = hangingApi({ overrides });
  if (hang) server.hang(hang, as);
  const view = await renderPage(route, { api: server.api });
  const q = (selector) => view.container.querySelector(selector);
  const text = (selector) => (q(selector) ? pageText(q(selector)) : '');
  // Let `ms` of the pollers' time pass, then the answers arrive.
  const later = async (ms) => {
    await advance(ms);
    await settle(server.api);
  };
  return { ...view, server, q, text, later };
}

describe('Dashboard with a backend that never answers', () => {
  it('on first load, says so instead of loading for ever', async () => {
    const t = await open('/dashboard', { hang: () => true });
    expect(t.text('.sidebar-footer')).toMatch(/Checking GPUs/);
    await t.later(15000);
    expect(t.text('.sidebar-footer')).toMatch(/Backend unreachable/);
    expect(t.text('.gpu-status-row')).toMatch(/GET \/status failed: no answer within 15 seconds/);
    expect(t.text('.loadout-banner')).toMatch(/no answer within 15 seconds/);
    expect(t.text('.activity-feed')).toMatch(/API unreachable/);
    expect(t.text('.system-metrics')).toMatch(/API unreachable/);
    expect(t.text('.service-health-grid')).toMatch(/Loading services/);   // 30 s for this one
    await t.later(15000);
    expect(t.text('.service-health-grid')).toMatch(/no answer within 30 seconds/);
    expect(t.text('.service-health-grid')).not.toMatch(/Loading services/);
  });

  it('after good data, marks it as old, keeps polling and recovers', async () => {
    const t = await open('/dashboard');
    expect(t.text('.loadout-banner')).not.toMatch(/Unavailable/);
    const uptime = () => pageText(t.container.querySelectorAll('.sidebar-footer-item')[1]);
    expect(uptime()).not.toBe('uptime —');

    t.server.hang();
    await t.later(60000);
    expect(t.text('.gpu-status-row')).toMatch(/GPU status refresh.*no answer within \d+ seconds.*last reading/);
    expect(t.text('.loadout-banner')).toMatch(/active loadout refresh.*last status received/);
    expect(t.text('.loadout-banner')).toMatch(/inference-4gpu/);
    expect(t.text('.sidebar-footer')).toMatch(/Backend unreachable/);
    expect(uptime()).toBe('uptime —');
    expect(t.text('.service-health-grid')).toMatch(/no answer within 30 seconds\. Showing the last list/);
    expect(t.text('.topbar')).toMatch(/service counts out of date/);
    expect(t.text('.activity-feed')).toMatch(/API unreachable/);
    expect(t.server.held.filter((h) => h.path === '/status').length).toBeGreaterThan(1);

    t.server.recover();
    await t.later(130000);      // the longest a request still waiting can take
    expect(t.text('.gpu-status-row')).not.toMatch(/Unavailable/);
    expect(t.text('.loadout-banner')).not.toMatch(/Unavailable/);
    expect(t.text('.sidebar-footer')).not.toMatch(/Backend unreachable/);
    expect(uptime()).not.toBe('uptime —');
    expect(t.text('.service-health-grid')).not.toMatch(/Unavailable/);
    expect(t.text('.topbar')).not.toMatch(/out of date/);
    expect(t.text('.activity-feed')).not.toMatch(/API unreachable/);
  });

  it('gives up on a body that never ends, too', async () => {
    const t = await open('/dashboard');
    t.server.hang(['/status', '/api/services'], 'body');
    await t.later(45000);
    expect(t.text('.gpu-status-row')).toMatch(/no answer within \d+ seconds/);
    expect(t.text('.service-health-grid')).toMatch(/no answer within 30 seconds/);
    expect(t.server.held.filter((h) => h.path === '/status').length).toBeGreaterThan(1);
  });

  it('never has two requests of one poll waiting', async () => {
    const t = await open('/dashboard');
    t.server.hang();
    let most = 0;
    for (let i = 0; i < 300; i++) {
      await advance(1000);
      for (const { path } of t.server.held) most = Math.max(most, t.server.open(path));
    }
    expect(most).toBe(1);
    // and ever fewer of them: five minutes at 3 s would be 100 /status requests
    const asked = t.server.held.filter((h) => h.path === '/status').length;
    expect(asked).toBeGreaterThan(3);
    expect(asked).toBeLessThan(12);
  });

  it('unmounting aborts what is waiting, leaves no timer and reports no error', async () => {
    const t = await open('/dashboard');
    t.server.hang();
    await advance(11000);
    const waiting = t.server.held.filter((h) => h.signal && !h.signal.aborted);
    expect(waiting.map((h) => h.path)).toEqual(expect.arrayContaining(
      ['/status', '/api/services', '/api/metrics/system']));
    const errors = t.con.errors.length;
    t.unmount();
    await advance(0);
    expect(waiting.every((h) => h.signal.aborted)).toBe(true);
    expect(t.con.errors.slice(errors)).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('other pollers with a backend that never answers', () => {
  it('Loadout: the list and the switch progress are marked as old', async () => {
    const t = await open('/loadout', { overrides: { 'GET /status': (r) => ({ ...d.status({ now: r.now }), switching: true }) } });
    t.server.hang();
    await t.later(90000);
    expect(t.text('.loadout-page')).toMatch(/Could not refresh the loadouts \(no answer within \d+ seconds\)/);
    expect(t.text('.switching-banner')).toMatch(/switch progress.*last status received/);
  });

  it('Loadout: a list whose body never ends is "no answer", not a broken list', async () => {
    const t = await open('/loadout');
    t.server.hang(['/loadouts'], 'body');
    await t.later(60000);                           // the next poll of the list
    await t.later(15000);
    expect(t.text('.loadout-page')).toMatch(/Could not refresh the loadouts \(no answer within 15 seconds\)/);
  });

  it('Monitor: the live tiles say unavailable, and come back', async () => {
    const t = await open('/monitor');
    const tiles = () => t.text('.monitor-page');
    expect(tiles()).not.toMatch(/Could not reach/);
    t.server.hang(['/api/metrics/gpu', '/api/metrics/system', '/api/metrics/containers']);
    await t.later(50000);
    expect(tiles()).toMatch(/Could not reach \/api\/metrics\/gpu/);
    expect(tiles()).toMatch(/per-core CPU load.*API unreachable/);
    expect(tiles()).toMatch(/no answer within 30 seconds/);
    t.server.recover();
    await t.later(130000);
    expect(tiles()).not.toMatch(/Could not reach|API unreachable|no answer within/);
  });

  it('Settings > Network: the poll and Refresh both give up', async () => {
    const t = await open('/settings', { hang: ['/api/network'] });
    const section = () => t.text('.network-section');
    expect(section()).toMatch(/Loading network config/);
    await t.later(30000);
    expect(section()).toMatch(/no answer within 30 seconds/);

    const button = () => within(t.container).getByRole('button', { name: 'Refresh network status' });
    await act(async () => { fireEvent.click(button()); });
    expect(button().getAttribute('aria-disabled')).toBe('true');
    await t.later(30000);
    expect(button().getAttribute('aria-disabled')).toBe('true'); // as long as the poll would now wait
    await t.later(30000);
    expect(button().hasAttribute('aria-disabled')).toBe(false);
    expect(t.q('.network-section [role="alert"]')?.textContent).toMatch(/no answer within 60 seconds/);

    // The poll rounds skipped during the Refresh leave the poll its longer time.
    for (let i = 0; i < 60 && t.server.open('/api/network') === 0; i++) await advance(1000);
    expect(t.server.open('/api/network')).toBe(1);
    await advance(45000);
    expect(t.server.open('/api/network')).toBe(1);
  });

  it('Settings > Network: polling goes on after a Refresh', async () => {
    const t = await open('/settings');
    const asked = () => t.server.api.calls.filter((r) => r.path === '/api/network').length;
    await act(async () => { fireEvent.click(within(t.container).getByRole('button', { name: 'Refresh network status' })); });
    await settle(t.server.api);
    const before = asked();
    await t.later(65000);
    expect(asked()).toBeGreaterThan(before);
  });

  it('alerts: gives up on the request and asks again', async () => {
    const t = await open('/monitor');
    t.server.hang(['/api/alerts']);
    await t.later(120000);
    const asked = t.server.held.filter((h) => h.path === '/api/alerts');
    expect(asked.length).toBeGreaterThan(1);
    expect(asked[0].signal.aborted).toBe(true);
    expect(t.server.open('/api/alerts')).toBeLessThanOrEqual(1);
  });

  it('Settings > Network: leaving the page aborts a Refresh that is waiting', async () => {
    const t = await open('/settings');
    t.server.hang(['/api/network']);
    await act(async () => { fireEvent.click(within(t.container).getByRole('button', { name: 'Refresh network status' })); });
    expect(t.server.open('/api/network')).toBe(1);
    t.unmount();
    await advance(0);
    expect(t.server.open('/api/network')).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('Models: a download status that stops answering is marked as old', async () => {
    const running = { status: 'running', repo_id: 'Qwen/Qwen3-8B', local_name: 'qwen3-8b', percent: 40 };
    const t = await open('/resources', { overrides: { 'GET /api/models/vllm/download/status': () => running } });
    expect(t.text('.dl-status')).not.toMatch(/could not be read/);
    t.server.hang(['/api/models/vllm/download/status']);
    await t.later(20000);
    expect(t.text('.dl-status')).toMatch(/could not be read; this is the last progress received/);
  });

  it('Setup: the handoff says it cannot read the status', async () => {
    fakePollTimers();
    sessionStorage.setItem('setup_step', '6');
    sessionStorage.setItem('setup_data', JSON.stringify({ profile: 'inference-4gpu' }));
    const server = hangingApi({
      overrides: { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) },
    });
    server.hang(['/status']);
    const view = await renderPage('/setup', { api: server.api });
    expect(pageText(view.container)).toMatch(/Reading the stack status/);
    await advance(15000);
    await settle(server.api);
    expect(pageText(view.container)).toMatch(/Could not read the stack status: no answer within 15 seconds/);
  });
});
