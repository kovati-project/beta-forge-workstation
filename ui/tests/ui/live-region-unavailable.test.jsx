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
    const tab = (name) => click(view.api, within(page.querySelector('.ops-tabs')).getByRole('button', { name }));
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
      await settle(api);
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
    const pick = ranges[index].getAttribute('aria-checked') === 'true' ? ranges[0] : ranges[index];
    state.down = true;
    await click(api, pick);
    const [first] = alerts(history);
    expect(announced(history)).toEqual([first]);
    await later(api, 60000); // the refresh does not say it again
    expect(announced(history)).toEqual([first]);
    await click(api, [...ranges].find((b) => b !== pick));
    expect(alerts(history)[0]).not.toBe(first);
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
    const [a, b] = ranges.filter((r) => r.getAttribute('aria-checked') !== 'true');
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
      overrides: { 'GET /api/services/axolotl/logs': () => fail('no container'),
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
        'GET /api/services/axolotl/logs': () => fail('AXO reason'),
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
    expect(seen.filter((text) => /vllm-embed logs.*AXO/.test(text))).toEqual([]);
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

  it('Models: a later background refresh with another reason is not an alert', async () => {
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
    // registering a local model reloads the list without the user asking for it
    await click(api, within(container).getAllByRole('button', { name: 'Register' })[0]);
    await act(() => new Promise((r) => setTimeout(r, 150)));
    expect(alert.textContent).not.toContain('second reason');
    expect(announced(section).map((el) => el.getAttribute('role'))).toEqual(['status']);
    expect(section.querySelector('[role="status"]').textContent).toContain('second reason');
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
      overrides: { 'GET /status': until(state, '/status') },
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
    expect(container.querySelectorAll('.gpu-status-row .gpu-card-warning')).toHaveLength(4);
    expect(container.querySelectorAll('.gpu-status-row [role="status"]')).toHaveLength(0);
  });

  it('GPU cards: unreadable telemetry is said by one card', async () => {
    const { container } = await renderPage('/', {
      overrides: { 'GET /status': () => ({ gpus: [], gpu_telemetry: { available: false, error: 'no NVML' } }) },
    });
    expect(container.querySelectorAll('.gpu-status-row .gpu-card-warning')).toHaveLength(4);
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
