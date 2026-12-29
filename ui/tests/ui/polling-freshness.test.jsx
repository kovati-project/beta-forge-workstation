// Polling, re-render and data-freshness (#287): one request at a time, no polls
// while the tab is hidden, one poll per endpoint, state that does not change
// when nothing changed, and pages whose URL says what they show.
import { act, fireEvent, renderHook, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { FakeEventSource } from './setup.js';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { startPoll } from '../../src/utils/poll.js';
import { usePoll } from '../../src/hooks/usePoll';
import { appReducer } from '../../src/context/appReducer';
import { useLogStream } from '../../src/hooks/useTraining.js';

afterEach(() => {
  vi.useRealTimers();
  delete document.visibilityState; // back to the jsdom getter ('visible')
});

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};
const pause = (ms = 50) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const setVisibility = (value) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
  document.dispatchEvent(new Event('visibilitychange'));
};

describe('startPoll', () => {
  it('waits for a slow request instead of stacking more, and stops cleanly', async () => {
    vi.useFakeTimers();
    const gates = [];
    const tick = vi.fn(() => { const g = deferred(); gates.push(g); return g.promise; });
    const poller = startPoll(tick, 1000);
    expect(tick).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10000);
    expect(tick).toHaveBeenCalledTimes(1);          // still waiting for the first answer
    gates[0].resolve();
    await vi.advanceTimersByTimeAsync(999);
    expect(tick).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(tick).toHaveBeenCalledTimes(2);          // next one an interval after the answer
    const { active } = tick.mock.calls[1][0];
    poller.stop();
    expect(active()).toBe(false);                   // a late answer can tell it is stale
    gates[1].resolve();
    await vi.advanceTimersByTimeAsync(10000);
    expect(tick).toHaveBeenCalledTimes(2);
  });

  it('pauses while the tab is hidden and polls at once when it is shown again', async () => {
    vi.useFakeTimers();
    const tick = vi.fn(async () => {});
    const poller = startPoll(tick, 1000);
    await vi.advanceTimersByTimeAsync(0);
    expect(tick).toHaveBeenCalledTimes(1);
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(60000);
    expect(tick).toHaveBeenCalledTimes(1);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(tick).toHaveBeenCalledTimes(2);
    poller.stop();
  });

  it('asks for nothing when it starts in a hidden tab, until the tab is shown', async () => {
    vi.useFakeTimers();
    setVisibility('hidden');
    const tick = vi.fn(async () => {});
    const poller = startPoll(tick, 1000);
    await vi.advanceTimersByTimeAsync(60000);
    expect(tick).not.toHaveBeenCalled();
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(1000);
    expect(tick).toHaveBeenCalledTimes(2);          // at once, and the loop goes on
    poller.stop();
  });

  it('does not go on when the answer comes after the tab was hidden', async () => {
    vi.useFakeTimers();
    const gate = deferred();
    const tick = vi.fn(() => gate.promise);
    const poller = startPoll(tick, 1000);
    setVisibility('hidden');                        // the first request is still out
    gate.resolve();
    await vi.advanceTimersByTimeAsync(60000);
    expect(tick).toHaveBeenCalledTimes(1);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(tick).toHaveBeenCalledTimes(2);
    poller.stop();
  });

  it('does not ask twice when the tab is shown again while a request is out', async () => {
    vi.useFakeTimers();
    const gate = deferred();
    const tick = vi.fn(() => gate.promise);
    const poller = startPoll(tick, 1000);
    setVisibility('hidden');
    setVisibility('visible');
    gate.resolve();
    await vi.advanceTimersByTimeAsync(999);
    expect(tick).toHaveBeenCalledTimes(1);          // that answer is new enough
    await vi.advanceTimersByTimeAsync(1);
    expect(tick).toHaveBeenCalledTimes(2);
    poller.stop();
  });
});

describe('usePoll', () => {
  it('takes the interval as a function too, as startPoll does, and reads the latest one (#440)', async () => {
    vi.useFakeTimers();
    const tick = vi.fn(async () => {});
    const { rerender, unmount } = renderHook(({ ms }) => usePoll(tick, () => ms), { initialProps: { ms: 1000 } });
    await advance(999);
    expect(tick).toHaveBeenCalledTimes(1);          // not a tight loop
    await advance(1);
    expect(tick).toHaveBeenCalledTimes(2);
    rerender({ ms: 5000 });
    await advance(1000);                            // the wait already scheduled
    await advance(4999);
    expect(tick).toHaveBeenCalledTimes(3);
    await advance(1);
    expect(tick).toHaveBeenCalledTimes(4);
    unmount();
  });
});

describe('/status polling', () => {
  it('never has two /status requests in flight when /status is slow', async () => {
    fakePollTimers();
    const gate = deferred();
    const api = await renderPage('/dashboard', {
      wait: false,
      overrides: { 'GET /status': (req) => gate.promise.then(() => d.status({ now: req.now })) },
    }).then((v) => v.api);
    await pause();
    expect(api.callsTo('/status')).toHaveLength(1);
    await advance(10000);                           // 10 intervals of 1-3 s
    expect(api.callsTo('/status')).toHaveLength(1);
    gate.resolve();
    await pause();
    await advance(3000);
    expect(api.callsTo('/status')).toHaveLength(2);
  });

  it('stops polling while the tab is hidden', async () => {
    fakePollTimers();
    const { api } = await renderPage('/dashboard');
    setVisibility('hidden');
    await settle(api);
    const before = { status: api.callsTo('/status').length, services: api.callsTo('/api/services').length };
    await advance(60000);
    expect(api.callsTo('/status')).toHaveLength(before.status);
    expect(api.callsTo('/api/services')).toHaveLength(before.services);
    setVisibility('visible');
    await settle(api);
    expect(api.callsTo('/status')).toHaveLength(before.status + 1);
  });

  // Caddy's 502 for an API that does not answer has no body (an answer of the
  // API itself would carry its reason: signed-out-unreachable.test.jsx).
  it('the sidebar says the backend is unreachable when /status fails', async () => {
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => reply(502) },
    });
    const footer = container.querySelector('.sidebar-footer');
    expect(pageText(footer)).toMatch(/Backend unreachable/);
    expect(footer.querySelector('.dot-red')).not.toBeNull();
    expect(footer.querySelector('.dot-green')).toBeNull();
  });
});

describe('one poll per endpoint', () => {
  it('/api/metrics/system is requested once for the sidebar and the Monitor overview', async () => {
    const { api } = await renderPage('/monitor');
    expect(api.callsTo('/api/metrics/system')).toHaveLength(1);
  });

  it('/api/metrics/system is requested once for the sidebar and the Dashboard', async () => {
    const { api } = await renderPage('/dashboard');
    expect(api.callsTo('/api/metrics/system')).toHaveLength(1);
  });

  it('/loadouts is not polled every 3 s', async () => {
    fakePollTimers();
    const { api } = await renderPage('/loadout');
    // once on load, and again when the first /status reports the active loadout
    const loaded = api.callsTo('/loadouts').length;
    expect(loaded).toBeLessThanOrEqual(2);
    await advance(15000);
    await settle(api);
    expect(api.callsTo('/loadouts')).toHaveLength(loaded);
  });
});

describe('app state', () => {
  const init = {
    activeProfile: null, switching: false, lastSwitched: null, runningServices: [], lastError: null,
    gpus: [], gpuTelemetry: null, switchTarget: null, services: {}, servicesLoaded: false,
    servicesError: null, serverServices: null, pendingServices: {}, statusError: null,
    alertCount: 0, alerts: null, systemMode: 'workstation',
  };

  it('a /status or /api/services answer with nothing new keeps the same state object', () => {
    const status = d.status({ now: 1 });
    const s1 = appReducer(init, { type: 'SET_GPU_STATUS', payload: status, now: 1 });
    const s2 = appReducer(s1, { type: 'SET_GPU_STATUS', payload: JSON.parse(JSON.stringify(status)), now: 2 });
    expect(s2).toBe(s1);
    const s3 = appReducer(s2, { type: 'SET_SERVICES', payload: { services: d.services() } });
    const s4 = appReducer(s3, { type: 'SET_SERVICES', payload: { services: d.services() } });
    expect(s4).toBe(s3);
    // a change replaces only what changed
    const s5 = appReducer(s4, { type: 'SET_GPU_STATUS', payload: { ...status, active_profile: 'other' }, now: 3 });
    expect(s5).not.toBe(s4);
    expect(s5.gpus).toBe(s4.gpus);
    expect(s5.services).toBe(s4.services);
  });

  it('a start in flight keeps "starting" through a poll that still says stopped', () => {
    let s = appReducer(init, { type: 'SET_SERVICES', payload: { services: d.services() } });
    s = appReducer(s, { type: 'SERVICE_ACTION_STARTED', payload: { name: 'comfyui', status: 'starting' } });
    s = appReducer(s, { type: 'SERVICE_ACTION_STARTED', payload: { name: 'axolotl', status: 'starting' } });
    s = appReducer(s, { type: 'SET_SERVICES', payload: { services: d.services() } });
    expect(s.services.comfyui.status).toBe('starting');
    expect(s.services.axolotl.status).toBe('starting');
    s = appReducer(s, { type: 'SERVICE_ACTION_ENDED', payload: 'comfyui' });
    expect(s.services.comfyui.status).toBe('stopped');
    expect(s.services.axolotl.status).toBe('starting');
  });
});

describe('Tools', () => {
  const card = (container, name) => container.querySelector(`#svc-${name}`);

  it('two quick starts both show "starting", a poll does not flip them back, and a refusal is not left stuck', async () => {
    fakePollTimers();
    const gate = deferred();
    const refuse = () => gate.promise.then(() => reply(409, { detail: 'activate a loadout first' }));
    const { container } = await renderPage('/tools', {
      overrides: { 'POST /api/services/comfyui/start': refuse, 'POST /api/services/vllm-pair-a/start': refuse },
    });
    await act(async () => {
      fireEvent.click(card(container, 'comfyui').querySelector('input[type="checkbox"]'));
      fireEvent.click(card(container, 'vllm-pair-a').querySelector('input[type="checkbox"]'));
    });
    expect(pageText(card(container, 'comfyui'))).toMatch(/Starting/);
    expect(pageText(card(container, 'vllm-pair-a'))).toMatch(/Starting/);
    await advance(10000);                           // the services poll answers "stopped"
    await pause();
    expect(pageText(card(container, 'comfyui'))).toMatch(/Starting/);
    gate.resolve();
    await pause(100);
    expect(pageText(container)).toMatch(/activate a loadout first/);
    expect(pageText(card(container, 'comfyui'))).toMatch(/Stopped/);
    expect(pageText(card(container, 'vllm-pair-a'))).toMatch(/Stopped/);
  });

  it('lists services no group names under "Other" and counts what it shows', async () => {
    const services = {
      ...d.services(),
      redis: { status: 'running', port: 6379, gpus: [] },
      caddy: { status: 'running', port: 443, gpus: [] },
    };
    const { container } = await renderPage('/tools', { overrides: { 'GET /api/services': () => services } });
    const shown = container.querySelectorAll('.service-card').length;
    expect(shown).toBe(Object.keys(services).length);
    expect(pageText(container.querySelector('.tools-header'))).toMatch(new RegExp(`· ${shown} services`));
    const groups = [...container.querySelectorAll('.service-group')];
    const other = groups.find((g) => g.querySelector('.group-name').textContent === 'Other');
    expect(other).toBeTruthy();
    expect(other.querySelector('#svc-redis')).not.toBeNull();
    expect(other.querySelector('#svc-caddy')).not.toBeNull();
  });
});

describe('URLs that say what is shown', () => {
  it('Resources: opening the page adds no history entry, tabs replace it, and a ?tab= change is followed', async () => {
    const { container, api } = await renderPage('/resources');
    expect(window.location.hash).toBe('#/resources');
    const length = window.history.length;
    await act(async () => { fireEvent.click(within(container).getByRole('tab', { name: 'Datasets' })); });
    await settle(api);
    expect(window.location.hash).toBe('#/resources?tab=datasets');
    expect(window.history.length).toBe(length);
    await act(async () => { window.location.hash = '#/resources?tab=storage'; });
    await settle(api);
    expect(container.querySelector('.storage-tab')).not.toBeNull();
    expect(container.querySelector('.datasets-tab')).toBeNull();
  });

  it('Help: the section is in the path (#/help/:section)', async () => {
    const { container, api } = await renderPage('/help/tools');
    expect(container.querySelector('.help-section-title').textContent).toBe('Tools');
    await act(async () => { fireEvent.click(within(container.querySelector('.help-nav')).getByRole('button', { name: 'Monitor' })); });
    await settle(api);
    expect(window.location.hash).toBe('#/help/monitor');
    expect(container.querySelector('.help-section-title').textContent).toBe('Monitor');
  });

  it('Help: an old #/help?section= link opens that section at its new path', async () => {
    const { container } = await renderPage('/help?section=tools');
    expect(window.location.hash).toBe('#/help/tools');
    expect(container.querySelector('.help-section-title').textContent).toBe('Tools');
  });
});

describe('LLM traces filter', () => {
  it('asks once when the typing pauses, not on every keystroke', async () => {
    const { container, api } = await renderPage('/monitor/traces');
    expect(api.callsTo('/api/traces')).toHaveLength(1);
    const input = within(container).getByPlaceholderText('Exact name...');
    for (const value of ['q', 'qw', 'qwe', 'qwen']) {
      await act(async () => { fireEvent.change(input, { target: { value } }); });
    }
    await pause(400);
    await settle(api);
    expect(api.callsTo('/api/traces')).toHaveLength(2);
    expect(api.callsTo('/api/traces')[1].query).toMatch(/name=qwen/);
    expect(api.callsTo('/api/traces')[1].query).not.toMatch(/model=/);
    // the list stayed on screen while the new one loaded
    expect(pageText(container)).not.toMatch(/Loading traces/);
  });

  // GET /api/traces reads min_latency and ignores names it does not know, so the
  // old latency_min left the filter doing nothing without any error.
  it('sends the latency filter under the name the API reads', async () => {
    const { container, api } = await renderPage('/monitor/traces');
    const input = within(container).getByLabelText('Minimum latency in seconds');
    await act(async () => { fireEvent.change(input, { target: { value: '5' } }); });
    await pause(400);
    await settle(api);
    expect(api.callsTo('/api/traces')[1].query).toMatch(/min_latency=5/);
  });
});

describe('Operations', () => {
  it('Refresh reloads the panel', async () => {
    const { container, api } = await renderPage('/operations');
    expect(api.callsTo('/api/operations/health')).toHaveLength(1);
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Refresh' })); });
    await settle(api);
    expect(api.callsTo('/api/operations/health')).toHaveLength(2);
    expect(api.callsTo('/api/operations/services')).toHaveLength(2);
  });

  it('a slow log answer for the previous service does not replace the selected one', async () => {
    const gate = deferred();
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'GET /api/operations/logs': (req) => {
          const service = req.query.get('service') || 'loadout-manager';
          const body = { ...d.opsLogs(service), logs: [{ timestamp: null, level: 'INFO', message: `from ${service}` }] };
          return service === 'caddy' ? gate.promise.then(() => body) : body;
        },
      },
    });
    await act(async () => { fireEvent.click(within(container).getByRole('tab', { name: 'Logs' })); });
    const select = container.querySelector('.ops-section select');
    await act(async () => { fireEvent.change(select, { target: { value: 'caddy' } }); });
    await act(async () => { fireEvent.change(select, { target: { value: 'loadout-manager' } }); });
    await pause();
    gate.resolve();
    await settle(api);
    expect(pageText(container)).toMatch(/from loadout-manager/);
    expect(pageText(container)).not.toMatch(/from caddy/);
  });

  it('"Run Diagnostics" runs them again', async () => {
    const { container, api } = await renderPage('/operations');
    await act(async () => { fireEvent.click(within(container).getByRole('tab', { name: 'Maintenance' })); });
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Run Diagnostics' })); });
    await settle(api);
    expect(api.callsTo('/api/operations/diagnostics')).toHaveLength(2);
    expect(pageText(container)).toMatch(/System Diagnostics/);
  });
});

describe('useLogStream', () => {
  const streams = () => FakeEventSource.instances;

  it('starts over for a new service, escapes the name, and reconnects after a back-off', async () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(({ name }) => useLogStream(name), { initialProps: { name: 'axolotl' } });
    expect(streams()[0].url).toBe('/api/services/axolotl/logs/stream?tail=200');
    await act(async () => { streams()[0].emit('2026-11-29T10:00:01.000000000Z one'); });
    await act(async () => { streams()[0].emit('2026-11-29T10:00:02.000000000Z two'); });
    expect(result.current.lines).toHaveLength(2);
    expect(result.current.firstSeq).toBe(0);

    await act(async () => { streams()[0].fail(); });
    expect(streams()[0].closed).toBe(true);
    expect(result.current.error).toMatch(/reconnecting/);
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(streams()).toHaveLength(2);
    // the replayed tail is not shown twice
    await act(async () => { streams()[1].emit('2026-11-29T10:00:02.000000000Z two'); });
    await act(async () => { streams()[1].emit('2026-11-29T10:00:03.000000000Z three'); });
    expect(result.current.lines.map((l) => l.split(' ')[1])).toEqual(['one', 'two', 'three']);

    rerender({ name: 'kohya ss' });
    expect(result.current.lines).toEqual([]);
    expect(streams()[1].closed).toBe(true);
    expect(streams()[2].url).toBe('/api/services/kohya%20ss/logs/stream?tail=200');
  });

  it('numbers lines so a key stays with its line as the window slides', async () => {
    const { result } = renderHook(() => useLogStream('axolotl'));
    for (let i = 0; i < 205; i++) {
      await act(async () => { streams()[0].emit(`line ${i}`); });
    }
    expect(result.current.lines).toHaveLength(200);
    expect(result.current.firstSeq).toBe(5);
    expect(result.current.lines[0]).toBe('line 5');
  });
});
