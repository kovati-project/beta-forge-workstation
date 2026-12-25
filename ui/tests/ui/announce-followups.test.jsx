// Follow-ups from the #562 review: what answers the user's own action is
// announced, again when the same message repeats, and an older vLLM list read
// that answers late never alerts over a newer one.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
const fail = (message) => reply(500, { detail: { message } });
const real = createMockApi();
const answer = async (path) => (await real.fetch(path)).json();
const alertsIn = (root, selector) => [...root.querySelectorAll(`${selector}[role="alert"]`)];

const VLLM = '/api/models/vllm/local';
const vllmSection = (container) => container.querySelector('.vllm-section');
const localSection = (container) => container.querySelectorAll('.vllm-section')[1];

describe('vLLM list: the reload after Register or a finished download', () => {
  it('after Register an identical failure is announced again', async () => {
    const state = { down: false };
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { [`GET ${VLLM}`]: () => (state.down ? fail('same reason') : answer(VLLM)) },
    });
    state.down = true;
    const register = () => click(api, within(localSection(container)).getAllByRole('button', { name: 'Register' })[0]);
    await register();
    const [first] = alertsIn(vllmSection(container), '.unavailable');
    expect(first.textContent).toContain('same reason');
    expect(vllmSection(container).querySelector('[role="status"]').textContent).toBe('');
    await register();
    const [second] = alertsIn(vllmSection(container), '.unavailable');
    expect(second.textContent).toContain('same reason');
    expect(second).not.toBe(first);
  });

  it('after a finished download its failure is an alert', async () => {
    fakePollTimers();
    const state = { down: false, status: { status: 'running', repo_id: 'a/b', local_name: 'b', files: [] } };
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: {
        [`GET ${VLLM}`]: () => (state.down ? fail('after download') : answer(VLLM)),
        'GET /api/models/vllm/download/status': () => state.status,
      },
    });
    expect(alertsIn(vllmSection(container), '.unavailable')).toEqual([]);
    state.down = true;
    state.status = { ...state.status, status: 'done' };
    await act(async () => { vi.advanceTimersByTime(2100); });
    await settle(api);
    const [alert] = alertsIn(vllmSection(container), '.unavailable');
    expect(alert.textContent).toContain('after download');
  });

  it('a failure there when the tab opens is page content', async () => {
    const { container } = await renderPage('/resources?tab=models', {
      overrides: { [`GET ${VLLM}`]: () => fail('down from the start') },
    });
    expect(vllmSection(container).textContent).toContain('down from the start');
    expect(alertsIn(vllmSection(container), '.unavailable')).toEqual([]);
  });
});

describe('vLLM list: only the newest read is shown', () => {
  it('a newer success, then an older failure answering late: no alert', async () => {
    const held = [];
    let calls = 0;
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: {
        [`GET ${VLLM}`]: () => {
          calls += 1;
          // the read after Register is held, then fails
          if (calls === 2) return new Promise((resolve) => { held.push(() => resolve(fail('stale failure'))); });
          return answer(VLLM);
        },
      },
    });
    const quick = { limitMs: 400 };
    await click(api, within(localSection(container)).getAllByRole('button', { name: 'Register' })[0], quick);
    expect(held).toHaveLength(1);
    // a newer read, after Load, succeeds
    await click(api, vllmSection(container).querySelector('.load-row button'), quick);
    await confirmIfAsked(api);
    expect(calls).toBe(3);
    await act(async () => { held[0](); });
    await settle(api);
    const section = vllmSection(container);
    expect(section.querySelector('[role="alert"]')).toBeNull();
    expect(section.textContent).not.toContain('stale failure');
    expect(section.querySelector('.models-table')).not.toBeNull();
  });
});

describe('Local models scan', () => {
  it('a failed Rescan is an alert, again on a repeat; the first scan is page content', async () => {
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { 'GET /api/models/local': () => fail('scan failed') },
    });
    const section = localSection(container);
    expect(section.querySelector('.error-message').textContent).toContain('scan failed');
    expect(alertsIn(section, '.error-message')).toEqual([]);
    await click(api, within(section).getByRole('button', { name: 'Rescan' }));
    const [first] = alertsIn(section, '.error-message');
    expect(first.textContent).toContain('scan failed');
    await click(api, within(section).getByRole('button', { name: 'Rescan' }));
    const [second] = alertsIn(section, '.error-message');
    expect(second).not.toBe(first);
  });

  it('a failed Register is an alert, again on a repeat', async () => {
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { 'POST /api/models/local/register': () => fail('name taken') },
    });
    const section = localSection(container);
    const register = () => click(api, within(section).getAllByRole('button', { name: 'Register' })[0]);
    await register();
    const [first] = alertsIn(section, '.error-message');
    expect(first.textContent).toContain('name taken');
    await register();
    const [second] = alertsIn(section, '.error-message');
    expect(second).not.toBe(first);
  });
});

describe('Hugging Face search', () => {
  it('a failed Search is an alert, again on a repeat', async () => {
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { 'GET /api/models/hf/search': () => fail('hub unreachable') },
    });
    await click(api, within(container).getByRole('tab', { name: 'Browse Hugging Face' }));
    const section = container.querySelector('.models-section');
    const search = () => click(api, within(section).getByRole('button', { name: 'Search' }));
    await search();
    const [first] = alertsIn(section, '.error-message');
    expect(first.textContent).toContain('hub unreachable');
    await search();
    const [second] = alertsIn(section, '.error-message');
    expect(second).not.toBe(first);
  });
});

describe('Admin', () => {
  it('overview tiles a Refresh found unavailable are alerts, again on a repeat', async () => {
    const state = { down: false };
    const path = '/api/admin/users';
    const { container, api } = await renderPage('/admin', {
      overrides: { [`GET ${path}`]: () => (state.down ? fail('users gone') : answer(path)) },
    });
    const grid = container.querySelector('.status-grid');
    expect(alertsIn(grid, '.status-card')).toEqual([]);
    state.down = true;
    const refresh = () => click(api, container.querySelector('.admin-header button'));
    await refresh();
    const [first] = alertsIn(grid, '.status-card');
    expect(first.textContent).toMatch(/Active Users.*Unavailable: users gone/);
    await refresh();
    const [second] = alertsIn(grid, '.status-card');
    expect(second).not.toBe(first);
    expect(alertsIn(grid, '.status-card')).toHaveLength(1);
  });

  it('overview tiles unavailable when the page opens are page content', async () => {
    const { container } = await renderPage('/admin', { mode: 'unavailable' });
    const grid = container.querySelector('.status-grid');
    expect(grid.textContent).toContain('Unavailable');
    expect(alertsIn(grid, '.status-card')).toEqual([]);
  });

  it('the key form error is an alert, again on a repeat', async () => {
    const { container, api } = await renderPage('/admin/keys', {
      overrides: { 'POST /api/keys/generate': () => fail('keys file is read-only') },
    });
    const form = container.querySelector('.create-form');
    const generate = () => click(api, within(form).getByRole('button', { name: 'Generate' }));
    await generate();
    const [first] = alertsIn(form, '.form-error');
    expect(first.textContent).toBe('Key name is required');
    await generate();
    const [second] = alertsIn(form, '.form-error');
    expect(second).not.toBe(first);
    await act(async () => { fireEvent.change(within(form).getByLabelText('Key name'), { target: { value: 'ci' } }); });
    await generate();
    const [third] = alertsIn(form, '.form-error');
    expect(third.textContent).toContain('keys file is read-only');
    await generate();
    expect(alertsIn(form, '.form-error')[0]).not.toBe(third);
  });

  it('the key form error is not announced again on coming back to the tab', async () => {
    const { container, api } = await renderPage('/admin/keys');
    const keysForm = () => container.querySelector('.create-form');
    await click(api, within(keysForm()).getByRole('button', { name: 'Generate' }));
    expect(alertsIn(keysForm(), '.form-error')).toHaveLength(1);
    const tabs = container.querySelector('.admin-tabs') || container;
    await click(api, within(tabs).getByRole('button', { name: 'Overview' }));
    await click(api, within(tabs).getByRole('button', { name: /^API Keys/ }));
    expect(alertsIn(keysForm(), '.form-error')).toEqual([]);
  });
});

describe('LLM traces', () => {
  const typeFilter = async (api, section, value) => {
    await act(async () => {
      fireEvent.change(within(section).getByLabelText('Filter by model'), { target: { value } });
    });
    await act(() => new Promise((r) => setTimeout(r, 400))); // past the debounce
    await settle(api);
  };

  it('unavailable after a filter change is an alert, again on a repeat; on opening it is page content', async () => {
    const { container, api } = await renderPage('/monitor/traces', { mode: 'unavailable' });
    const section = container.querySelector('.llm-traces-section');
    expect(section.textContent).toContain('Traces unavailable');
    expect(alertsIn(section, '.empty')).toEqual([]);
    await typeFilter(api, section, 'qwen');
    const [first] = alertsIn(section, '.empty');
    expect(first.textContent).toContain('Traces unavailable');
    await typeFilter(api, section, 'qwen3');
    const [second] = alertsIn(section, '.empty');
    expect(second).not.toBe(first);
  });
});
