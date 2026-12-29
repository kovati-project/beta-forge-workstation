// Follow-ups to #557: an "Unavailable" that replaces data, or appears beside it,
// is announced once; the backend's loss is announced with the drawer closed too.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const later = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};
const button = (root, name) => within(root).getByRole('button', { name });
const fail = (message) => reply(500, { detail: { message } });
// The mock's own answer until `state.down`.
const real = createMockApi();
const until = (state, path, broken = () => fail('gone away')) => async () => (state.down
  ? broken()
  : (await real.fetch(path)).json());
const alerts = (root) => [...root.querySelectorAll('.unavailable[role="alert"]')];
const announced = (root) => [...root.querySelectorAll('[role="alert"], [role="status"], [aria-live]')]
  .filter((el) => /Unavailable|Backend unreachable/.test(el.textContent));

describe('Operations', () => {
  const open = async (overrides) => {
    const view = await renderPage('/operations', { overrides });
    const page = view.container.querySelector('.ops-container');
    const tab = (name) => click(view.api, within(page.querySelector('.ops-tabs')).getByRole('tab', { name }));
    return { ...view, page, tab };
  };

  it('a failed "Run diagnostics" is an alert, again on the next run', async () => {
    const { api, page, tab } = await open({ 'GET /api/operations/diagnostics': () => fail('gone') });
    await tab('Diagnostics');
    expect(alerts(page)).toEqual([]); // there when the page opened
    await tab('Maintenance');
    await click(api, button(page, 'Run Diagnostics'));
    const [first] = alerts(page);
    expect(first.textContent).toContain('diagnostics');
    await tab('Maintenance');
    await click(api, button(page, 'Run Diagnostics'));
    const [second] = alerts(page);
    expect(second).not.toBe(first); // a new element is read again
    // coming back to the tab does not repeat it
    await tab('Health');
    await tab('Diagnostics');
    expect(page.querySelector('.unavailable')).not.toBeNull();
    expect(alerts(page)).toEqual([]);
  });

  it.each([
    ['Health', '/api/operations/health'],
    [/Services/, '/api/operations/services'],
    ['Runbook', '/api/operations/runbook'],
    ['Logs', '/api/operations/logs'],
  ])('%s replaced by a Refresh is an alert', async (name, path) => {
    const state = { down: false };
    const { api, page, tab } = await open({ [`GET ${path}`]: until(state, path) });
    await tab(name);
    state.down = true;
    await click(api, button(page, 'Refresh'));
    expect(alerts(page).map((el) => el.textContent)).toEqual([expect.stringContaining('Unavailable')]);
  });

  it('a Refresh overtaken by a pick does not alert its reason under the new service', async () => {
    const gates = [];
    let held = false;
    const ok = until({ down: false }, '/api/operations/logs');
    const { api, page, tab } = await open({
      'GET /api/operations/logs': () => (held
        ? new Promise((resolve) => { gates.push(resolve); })
        : ok()),
    });
    await tab('Logs');
    held = true;
    const answer = async (index) => {
      await act(async () => { gates[index]({ available: false, reason: `reason ${index}`, logs: [] }); });
      // answered in order: the requests after this one are still held
      await settle(api, { held: gates.length - 1 - index });
    };
    // the mock waits for a promise an override returns
    await act(async () => { fireEvent.click(button(page, 'Refresh')); });
    const select = page.querySelector('select');
    await act(async () => { fireEvent.change(select, { target: { value: select.options[1].value } }); });
    await answer(0);
    expect(alerts(page)).toEqual([]);
    await answer(1);
    expect(alerts(page).map((el) => el.textContent)).toEqual([expect.stringContaining('reason 1')]);
  });

  // Logs whose answers are held: `gates[n](said)` answers the nth request held,
  // with a reason it cannot be read, or with a whole answer.
  const heldLogs = async () => {
    const gates = [];
    const state = { held: false };
    const down = (reason) => ({ available: false, reason, logs: [] });
    const view = await open({
      // the first service is already unreadable when the tab opens
      'GET /api/operations/logs': () => (state.held
        ? new Promise((resolve) => {
          gates.push((said) => resolve(typeof said === 'string' ? down(said) : said));
        })
        : down('old reason')),
    });
    await view.tab('Logs');
    state.held = true;
    const select = view.page.querySelector('select');
    const [a, b] = [...select.options].map((o) => o.value);
    const pick = (value) => act(async () => { fireEvent.change(select, { target: { value } }); });
    const refresh = () => act(async () => { fireEvent.click(button(view.page, 'Refresh')); });
    // Every alert element that appeared, and what it first said.
    const raised = new Map();
    let answered = 0;
    const answer = async (index, said) => {
      await act(async () => { gates[index](said); });
      answered += 1;
      await settle(view.api, { held: gates.length - answered });
      alerts(view.page).forEach((el) => { if (!raised.has(el)) raised.set(el, el.textContent); });
    };
    return { ...view, a, b, pick, refresh, answer, raised };
  };

  it('a Refresh overtaken by a pick does not alert the old reason under the new service', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await refresh();
    await pick(b);
    // the Refresh answers first; the pick is still in flight
    await answer(0, 'refresh reason');
    expect(alerts(page)).toEqual([]);
    await answer(1, 'picked reason');
    expect(alerts(page).map((el) => el.textContent)).toEqual([expect.stringContaining('picked reason')]);
  });

  it('a Refresh answering while a pick is pending does not show under the new service', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await refresh();
    await pick(b);
    await answer(0, 'refresh reason');
    expect(page.textContent).not.toContain('refresh reason');
  });

  it('nor do the log lines such a Refresh brings', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await refresh();
    await pick(b);
    await answer(0, { logs: [{ timestamp: null, level: 'INFO', message: 'old service line' }] });
    expect(page.textContent).not.toContain('old service line');
  });

  // 0: the Refresh, 1: the pick of another service, 2: picking the first one again
  it.each([
    [[0, 1, 2]], [[0, 2, 1]], [[1, 0, 2]], [[1, 2, 0]], [[2, 0, 1]], [[2, 1, 0]],
  ])('Refresh, then away and back: only the last pick alerts, answered in order %j', async (order) => {
    const { page, a, b, pick, refresh, answer, raised } = await heldLogs();
    await refresh();
    await pick(b);
    await pick(a);
    const reasons = ['refresh reason', 'away reason', 'back reason'];
    for (const [step, index] of order.entries()) {
      await answer(index, reasons[index]);
      expect(alerts(page)).toHaveLength(order.slice(0, step + 1).includes(2) ? 1 : 0);
    }
    expect([...raised.values()]).toEqual([expect.stringContaining('back reason')]);
    expect(page.querySelector('.unavailable').textContent).toContain('back reason');
  });

  // 0: the pick, 1: a Refresh clicked on the Logs tab while it is pending
  it.each([
    [[0, 1]], [[1, 0]],
  ])('a Refresh while a pick is pending alerts once for one outage, answered in order %j', async (order) => {
    const { page, b, pick, refresh, answer, raised } = await heldLogs();
    await pick(b);
    await refresh();
    for (const index of order) await answer(index, 'docker reason');
    expect([...raised.values()]).toEqual([expect.stringContaining('docker reason')]);
    expect(alerts(page)).toEqual([...raised.keys()]); // the same element: not read again
  });

  it('a pick answering after the Refresh that overtook it says nothing of its own', async () => {
    const { page, b, pick, refresh, answer, raised } = await heldLogs();
    await pick(b);
    await refresh();
    await answer(1, 'refresh reason');
    await answer(0, 'picked reason');
    expect([...raised.values()]).toEqual([expect.stringContaining('refresh reason')]);
    expect(page.querySelector('.unavailable').textContent).toContain('refresh reason');
  });

  const showTab = (page, name) => act(async () => {
    fireEvent.click(within(page.querySelector('.ops-tabs')).getByRole('tab', { name }));
  });

  it('a pick answered while a Refresh is still running is said then, not lost on leaving', async () => {
    const { page, b, pick, refresh, answer, raised } = await heldLogs();
    await pick(b);
    await refresh();
    await answer(0, 'docker reason');
    expect(alerts(page).map((el) => el.textContent)).toEqual([expect.stringContaining('docker reason')]);
    await showTab(page, 'Health');
    await answer(1, 'docker reason');
    await showTab(page, 'Logs');
    expect(alerts(page)).toEqual([]); // nothing left over
    expect(raised.size).toBe(1);
  });

  it('a Refresh that then finds another reason says that too', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await pick(b);
    await refresh();
    await answer(0, 'picked reason');
    const [first] = alerts(page);
    await answer(1, 'refresh reason');
    const [second] = alerts(page);
    expect(second).not.toBe(first);
    expect(second.textContent).toContain('refresh reason');
  });

  it('a pick left before its answer was never said, so the Refresh says it on return', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await pick(b);
    await refresh();
    await showTab(page, 'Health');
    await answer(0, 'docker reason');
    await showTab(page, 'Logs');
    expect(alerts(page)).toEqual([]);
    await answer(1, 'docker reason');
    expect(alerts(page)).toHaveLength(1);
  });

  // 0: a pick, 1: another, 2: the first again, 3: a Refresh
  it('an older pick of the same service is not said while a Refresh is running', async () => {
    const { page, a, b, pick, refresh, answer } = await heldLogs();
    await pick(b);
    await pick(a);
    await pick(b);
    await refresh();
    await answer(0, 'stale reason');
    expect(alerts(page)).toEqual([]);
  });

  it('a pick drops the alert already raised while its answer is pending', async () => {
    const { page, b, pick, refresh, answer } = await heldLogs();
    await refresh();
    await answer(0, 'refresh reason');
    expect(alerts(page)).toHaveLength(1);
    await pick(b);
    expect(alerts(page)).toEqual([]);
  });

  // 0: the pick, 1: a Refresh clicked on the Health tab while it is pending
  it.each([
    [[0, 1], 'picked reason'], [[1, 0], 'refresh reason'],
  ])('a Refresh on another tab leaves the alert to the pending pick, answered in order %j', async (order, said) => {
    const { page, b, pick, refresh, answer, raised } = await heldLogs();
    const open = (name) => act(async () => {
      fireEvent.click(within(page.querySelector('.ops-tabs')).getByRole('tab', { name }));
    });
    await pick(b);
    await open('Health');
    await refresh();
    await open('Logs');
    const reasons = ['picked reason', 'refresh reason'];
    for (const index of order) await answer(index, reasons[index]);
    expect([...raised.values()]).toEqual([expect.stringContaining(said)]);
  });

  it('the logs of a picked service that cannot be read', async () => {
    const state = { down: false };
    const { api, page, tab } = await open({ 'GET /api/operations/logs': until(state, '/api/operations/logs') });
    await tab('Logs');
    state.down = true;
    const select = page.querySelector('select');
    await act(async () => { fireEvent.change(select, { target: { value: select.options[1].value } }); });
    await settle(api);
    expect(alerts(page)).toHaveLength(1);
  });
});

describe('a section replaced by a Refresh', () => {
  it.each([
    ['/settings', '.config-section', '/api/config', 'Refresh configuration'],
    ['/settings', '.auth-section', '/api/auth/status', 'Refresh auth status'],
    ['/settings', '.stack-section', '/api/stack/images', 'Refresh image list'],
    ['/expose', '.api-keys-section', '/api/keys', 'Refresh API keys'],
  ])('%s %s', async (route, selector, path, label) => {
    const state = { down: false };
    const { container, api } = await renderPage(route, { overrides: { [`GET ${path}`]: until(state, path) } });
    const section = container.querySelector(selector);
    expect(section.querySelector('.unavailable')).toBeNull();
    state.down = true;
    await click(api, section.querySelector(`[aria-label="${label}"]`));
    expect(alerts(section).map((el) => el.textContent)).toEqual([expect.stringContaining('Unavailable')]);
  });

  it('Admin: the tab shown', async () => {
    const state = { down: false };
    const path = '/api/admin/users';
    const { container, api } = await renderPage('/admin/users', { overrides: { [`GET ${path}`]: until(state, path) } });
    state.down = true;
    await click(api, container.querySelector('.admin-header button'));
    expect(alerts(container)).toHaveLength(1);
  });

  it('Network: a failing Refresh is said in the region that was there', async () => {
    const state = { down: false };
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/network': until(state, '/api/network') },
    });
    const section = container.querySelector('.network-section');
    const region = section.querySelector('[role="status"]');
    expect(region?.textContent).toBe('');
    state.down = true;
    await click(api, section.querySelector('[aria-label="Refresh network status"]'));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(''); // once: as an alert, not also here
    expect(alerts(section)).toHaveLength(1);
  });

  it.each([
    ['after data was shown', false],
    ['after a failed first load', true],
  ])('Network: each failing Refresh is read again, %s', async (_, initial) => {
    const state = { down: initial };
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/network': until(state, '/api/network') },
    });
    const section = container.querySelector('.network-section');
    expect(alerts(section)).toEqual([]);
    state.down = true;
    const refresh = () => click(api, section.querySelector('[aria-label="Refresh network status"]'));
    await refresh();
    const [first] = alerts(section);
    expect(first.textContent).toContain('network configuration');
    await refresh();
    const [second] = alerts(section);
    expect(second).not.toBe(first);
    expect(announced(section)).toEqual([second]);
  });

  it('Network: a later poll with another reason moves to the status region', async () => {
    fakePollTimers();
    const state = { down: false, reason: 'first reason' };
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/network': until(state, '/api/network', () => fail(state.reason)) },
    });
    const section = container.querySelector('.network-section');
    state.down = true;
    await click(api, section.querySelector('[aria-label="Refresh network status"]'));
    const [alert] = alerts(section);
    await later(api, 30000); // the same reason: left as it is
    expect(announced(section)).toEqual([alert]);
    state.reason = 'second reason';
    await later(api, 30000);
    expect(alert.textContent).not.toContain('second reason');
    expect(announced(section).map((el) => [el.getAttribute('role'), el.textContent]))
      .toEqual([['status', expect.stringContaining('second reason')]]);
  });

  it('Network: a poll finding it uses the status region, also after an alert and a recovery', async () => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/network': until(state, '/api/network') },
    });
    const section = container.querySelector('.network-section');
    state.down = true;
    await click(api, section.querySelector('[aria-label="Refresh network status"]'));
    expect(alerts(section)).toHaveLength(1);
    state.down = false;
    await later(api, 30000);
    state.down = true;
    await later(api, 30000);
    expect(alerts(section)).toEqual([]);
    expect(announced(section).map((el) => el.getAttribute('role'))).toEqual(['status']);
  });

  it.each([
    ['1h', 1], ['6h', 2],
  ])('Resource history: a failed pick (%s) is an alert, once', async (_, index) => {
    fakePollTimers();
    const state = { down: false };
    const gpu = '/api/metrics/gpu/history';
    const host = '/api/metrics/system/history';
    const { container, api } = await renderPage('/monitor', {
      overrides: { [`GET ${gpu}`]: until(state, gpu), [`GET ${host}`]: until(state, host) },
    });
    const history = container.querySelector('.rh');
    const ranges = history.querySelectorAll('.rh-range-btn');
    const pick = ranges[index].getAttribute('aria-pressed') === 'true' ? ranges[0] : ranges[index];
    state.down = true;
    await click(api, pick);
    const [first] = alerts(history);
    expect(announced(history)).toEqual([first]);
    await later(api, 60000); // the refresh does not say it again
    expect(announced(history)).toEqual([first]);
    await click(api, [...ranges].find((b) => b !== pick));
    expect(alerts(history)[0]).not.toBe(first);
  });

  // Host history fails on a pick; `state` then changes what the polls find.
  const pickedRange = async (state) => {
    fakePollTimers();
    const gpu = '/api/metrics/gpu/history';
    const host = '/api/metrics/system/history';
    const gpuState = { down: false };
    const { container, api } = await renderPage('/monitor', {
      overrides: {
        [`GET ${gpu}`]: until(gpuState, gpu),
        [`GET ${host}`]: until(state, host, () => ({ available: false, reason: state.reason })),
      },
    });
    const history = container.querySelector('.rh');
    const ranges = [...history.querySelectorAll('.rh-range-btn')];
    const [a, b] = ranges.filter((r) => r.getAttribute('aria-pressed') !== 'true');
    const roles = () => announced(history).map((el) => el.getAttribute('role'));
    return { api, history, gpuState, a, b, roles };
  };

  it('Resource history: a poll losing and finding the GPU history does not alert the host again', async () => {
    const state = { down: false, reason: 'host reason' };
    const { api, history, gpuState, a, b, roles } = await pickedRange(state);
    state.down = true;
    await click(api, a);
    expect(roles()).toEqual(['alert']);
    gpuState.down = true;
    await later(api, 60000);
    expect(roles()).toEqual(['status']); // the GPU group says it
    gpuState.down = false;
    await later(api, 60000);
    expect(alerts(history)).toEqual([]);
    expect(history.textContent).toContain('host reason');
    await click(api, b); // the user asking again is an alert again
    expect(alerts(history)).toHaveLength(1);
  });

  it('Resource history: a poll finding the GPU history back does not raise the host alert', async () => {
    const state = { down: false, reason: 'host reason' };
    const { api, history, gpuState, a, roles } = await pickedRange(state);
    state.down = true;
    gpuState.down = true;
    await click(api, a);
    expect(alerts(history).map((el) => el.textContent)).toEqual([expect.stringContaining('gpu history')]);
    gpuState.down = false;
    await later(api, 60000);
    expect(roles()).toEqual(['status']);
  });

  it('Resource history: a poll with another reason is not an alert', async () => {
    const state = { down: false, reason: 'first reason' };
    const { api, a, roles, history } = await pickedRange(state);
    state.down = true;
    await click(api, a);
    expect(roles()).toEqual(['alert']);
    state.reason = 'second reason';
    await later(api, 60000);
    expect(roles()).toEqual(['status']);
    expect(announced(history)[0].textContent).toContain('second reason');
  });

  // Both histories are down (or the GPU one answers, with `gpu`), the GPU one
  // only when told: `answer(n, gpu)` answers its nth request held.
  const slowGpu = async () => {
    fakePollTimers();
    const gates = [];
    const state = { down: false, held: false, reason: 'host reason' };
    const gpuPath = '/api/metrics/gpu/history';
    const hostPath = '/api/metrics/system/history';
    const ok = until({ down: false }, gpuPath);
    const down = (reason) => ({ available: false, reason });
    const { container, api } = await renderPage('/monitor', {
      overrides: {
        [`GET ${gpuPath}`]: () => (state.held
          ? new Promise((resolve) => {
            gates.push(async (said) => resolve(said ? down(said) : await ok()));
          })
          : ok()),
        [`GET ${hostPath}`]: until(state, hostPath, () => down(state.reason)),
      },
    });
    const history = container.querySelector('.rh');
    const ranges = [...history.querySelectorAll('.rh-range-btn')];
    const first = ranges.find((r) => r.getAttribute('aria-pressed') === 'true');
    const other = ranges.find((r) => r !== first);
    // Every alert element that appeared, and what it first said.
    const raised = new Map();
    let answered = 0;
    const quiet = async () => {
      await settle(api, { held: gates.length - answered });
      alerts(history).forEach((el) => { if (!raised.has(el)) raised.set(el, el.textContent); });
    };
    state.held = true;
    state.down = true;
    const pick = async (range) => {
      await act(async () => { fireEvent.click(range); });
      await quiet();
    };
    const wait = async (ms) => {
      await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
      await quiet();
    };
    // A refresh finds the pick's request still open only after the computer slept:
    // the request then gets its 30 seconds once more (startDeadline).
    const wakeAndRefresh = async () => {
      await wait(25000);
      vi.setSystemTime(Date.now() + 3600000);
      await wait(35000);
    };
    const answer = async (index, said) => {
      await act(async () => { await gates[index](said); });
      answered += 1;
      await quiet();
    };
    const said = () => announced(history).map((el) => [el.getAttribute('role'), el.textContent]);
    return { state, history, first, other, pick, wakeAndRefresh, answer, raised, said };
  };

  it('Resource history: a slow GPU answer leaves the pick\'s host alert owed', async () => {
    const { state, history, other, pick, wakeAndRefresh, answer, said } = await slowGpu();
    await pick(other);
    expect(said()).toEqual([]); // waiting for the GPU group
    state.reason = 'another reason';
    await wakeAndRefresh();
    expect(said()).toEqual([]);
    await answer(1);
    expect(alerts(history).map((el) => el.textContent)).toEqual([expect.stringContaining('another reason')]);
    expect(said()).toHaveLength(1);
  });

  it('Resource history: a refresh that answers for the GPU before the pick does alerts', async () => {
    const { history, other, pick, wakeAndRefresh, answer, raised, said } = await slowGpu();
    await pick(other);
    await wakeAndRefresh();
    await answer(1, 'gpu reason');
    expect(said()).toEqual([['alert', expect.stringContaining('gpu reason')]]);
    // the older request, answering late, changes nothing
    await answer(0, 'late reason');
    expect(said()).toEqual([['alert', expect.stringContaining('gpu reason')]]);
    expect(history.textContent).not.toContain('late reason');
    expect(raised.size).toBe(1);
  });

  it('Resource history: going back before the GPU answers gives one alert for one outage', async () => {
    const { first, other, pick, answer, raised } = await slowGpu();
    await pick(other);
    await pick(first);
    expect(raised.size).toBe(0);
    await answer(1, 'gpu reason');
    expect([...raised.values()]).toEqual([expect.stringContaining('gpu history')]);
  });

  it('Resource history: going back to a failed range waits for its new answer', async () => {
    const state = { down: false, held: false };
    const paths = ['/api/metrics/gpu/history', '/api/metrics/system/history'];
    const overrides = Object.fromEntries(paths.map((path) => {
      const answer = until(state, path);
      return [`GET ${path}`, () => (state.held ? new Promise(() => {}) : answer())];
    }));
    const { container, api } = await renderPage('/monitor', { overrides });
    const history = container.querySelector('.rh');
    const ranges = [...history.querySelectorAll('.rh-range-btn')];
    const [a, b] = ranges.filter((r) => r.getAttribute('aria-pressed') !== 'true');
    state.down = true;
    await click(api, a);
    expect(alerts(history)).toHaveLength(1);
    state.held = true;
    await act(async () => { fireEvent.click(b); });
    await act(async () => { fireEvent.click(a); });
    expect(announced(history)).toEqual([]);
    expect(history.querySelector('.rh-loading')).not.toBeNull();
  });
});

describe('after other actions', () => {
  it('Log viewer: the logs of a picked service', async () => {
    const { container, api } = await renderPage('/monitor/logs', {
      overrides: { 'GET /api/services/loadout-manager/logs': () => fail('no container'),
        'GET /api/services/vllm-embed/logs': () => fail('no container') },
    });
    const section = container.querySelector('.log-viewer-section');
    expect(section.querySelector('.unavailable')).not.toBeNull();
    expect(alerts(section)).toEqual([]);
    const select = section.querySelector('select');
    await act(async () => { fireEvent.change(select, { target: { value: 'vllm-embed' } }); });
    await settle(api);
    expect(alerts(section)).toHaveLength(1);
  });

  it('Log viewer: the last service\'s failure never shows under the new name', async () => {
    const { container, api } = await renderPage('/monitor/logs', {
      overrides: {
        'GET /api/services/loadout-manager/logs': () => fail('MANAGER reason'),
        'GET /api/services/vllm-embed/logs': () => fail('EMBED reason'),
      },
    });
    const section = container.querySelector('.log-viewer-section');
    const seen = [];
    const observer = new MutationObserver(() => seen.push(section.textContent));
    observer.observe(section, { subtree: true, childList: true, characterData: true, attributes: true });
    await act(async () => { fireEvent.change(section.querySelector('select'), { target: { value: 'vllm-embed' } }); });
    await settle(api);
    observer.disconnect();
    expect(seen.filter((text) => /vllm-embed logs.*MANAGER/.test(text))).toEqual([]);
    expect(alerts(section).map((el) => el.textContent)).toEqual([expect.stringContaining('EMBED')]);
  });

  it('Admin: Back and Forward do not repeat an alert', async () => {
    const state = { down: false };
    const path = '/api/admin/users';
    const { container, api } = await renderPage('/admin/users', { overrides: { [`GET ${path}`]: until(state, path) } });
    state.down = true;
    await click(api, container.querySelector('.admin-header button'));
    expect(alerts(container)).toHaveLength(1);
    for (const hash of ['#/admin/logs', '#/admin/users']) {
      await act(async () => {
        window.history.pushState(null, '', hash);
        window.dispatchEvent(new PopStateEvent('popstate'));
      });
      await settle(api);
    }
    expect(container.querySelector('.unavailable')).not.toBeNull();
    expect(alerts(container)).toEqual([]);
  });

  it('Models: the list reload after Register is an alert, with a new reason too', async () => {
    const state = { down: false, reason: 'first reason' };
    const path = '/api/models/vllm/local';
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { [`GET ${path}`]: until(state, path, () => fail(state.reason)) },
    });
    const section = container.querySelector('.vllm-section');
    state.down = true;
    await click(api, section.querySelector('.load-row button'));
    await confirmIfAsked(api);
    const [alert] = alerts(section);
    state.reason = 'second reason';
    // registering a local model reloads the list: the user's action (#562 review)
    await click(api, within(container).getAllByRole('button', { name: 'Register' })[0]);
    await act(() => new Promise((r) => setTimeout(r, 150)));
    const [next] = alerts(section);
    expect(next).not.toBe(alert);
    expect(next.textContent).toContain('second reason');
    expect(announced(section)).toEqual([next]);
  });

  it('Models: a list refresh that fails after Load', async () => {
    const state = { down: false };
    const path = '/api/models/vllm/local';
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { [`GET ${path}`]: until(state, path) },
    });
    const section = container.querySelector('.vllm-section');
    const region = section.querySelector('[role="status"]');
    expect(region?.textContent).toBe('');
    state.down = true;
    const load = async () => {
      await click(api, section.querySelector('.load-row button'));
      await confirmIfAsked(api);
    };
    await load();
    const [first] = alerts(section);
    expect(first.textContent).toContain('vLLM models');
    expect(region.textContent).toBe('');
    expect(section.querySelector('.models-table')).not.toBeNull();
    await load();
    const [second] = alerts(section);
    expect(second).not.toBe(first);
    expect(announced(section)).toEqual([second]);
  });
});

describe('found by a poll', () => {
  it.each([
    ['/monitor', '.hs', '/api/metrics/containers', /container metrics/],
    ['/monitor/alerts', '.monitor-stack', '/api/alerts', /active alerts/],
  ])('%s', async (route, selector, path, what) => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage(route, { overrides: { [`GET ${path}`]: until(state, path) } });
    state.down = true;
    await later(api, 60000);
    const said = announced(container.querySelector(selector));
    expect(said.map((el) => el.textContent)).toEqual([expect.stringMatching(what)]);
    expect(said[0].getAttribute('role')).toBe('status');
  });

  it('Expose: one /api/services failure is announced once', async () => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage('/expose', {
      overrides: { 'GET /api/services': until(state, '/api/services') },
    });
    state.down = true;
    await later(api, 10000);
    expect(container.querySelector('.mcp-section .unavailable')).not.toBeNull();
    expect(announced(container.querySelector('.expose-page'))).toHaveLength(1);
  });
});

describe('the backend going away', () => {
  it('is announced from outside the drawer, which is hidden when closed', async () => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage('/', {
      // no answer at all (an answer with an error is "Backend error: ...")
      overrides: { 'GET /status': until(state, '/status', () => { throw new TypeError('Failed to fetch'); }) },
    });
    state.down = true;
    await later(api, 30000);
    const said = announced(container).filter((el) => /Backend unreachable/.test(el.textContent));
    expect(said).toHaveLength(1);
    expect(said[0].closest('.sidebar')).toBeNull();
    state.down = false;
    await later(api, 30000);
    expect(said[0].isConnected).toBe(true);
    expect(said[0].textContent).toMatch(/GPU/);
    expect(said[0].textContent).not.toMatch(/unreachable/);
  });

  it('GPU cards: a failed /status adds no status regions of their own', async () => {
    const { container } = await renderPage('/', { overrides: { 'GET /status': () => fail('down') } });
    expect(container.querySelectorAll('.gpu-status-row .gpu-card-warning')).toHaveLength(1);
    expect(container.querySelectorAll('.gpu-status-row [role="status"]')).toHaveLength(0);
  });

  it('GPU cards: unreadable telemetry is said by one card', async () => {
    const { container } = await renderPage('/', {
      overrides: { 'GET /status': () => ({ gpus: [], gpu_telemetry: { available: false, error: 'no NVML' } }) },
    });
    expect(container.querySelectorAll('.gpu-status-row .gpu-card-warning')).toHaveLength(1);
    expect(container.querySelectorAll('.gpu-status-row [role="status"]')).toHaveLength(1);
  });
});

it('Wizard: a public key that could not be copied is an alert', async () => {
  const clipboard = await import('../../src/utils/clipboard');
  const spy = vi.spyOn(clipboard, 'copyText').mockResolvedValue(false);
  const { default: Step4Network } = await import('../../src/components/setup/Step4Network.jsx');
  const { render } = await import('@testing-library/react');
  const api = createMockApi();
  vi.stubGlobal('fetch', api.fetch);
  const view = render(<Step4Network onComplete={() => {}} onData={() => {}} />);
  await act(async () => { fireEvent.click(button(view.container, /Continue/)); });
  await settle(api);
  await act(async () => { fireEvent.click(button(view.container, /Copy WireGuard/)); });
  expect(view.getByRole('alert').textContent).toMatch(/Could not copy/);
  spy.mockRestore();
  vi.unstubAllGlobals();
});
