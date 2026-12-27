// A start/stop in flight belongs to the service, not to the button that sent it:
// a remounted card (collapsed group, another page) is still busy and no second
// request goes out.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockApi } from '../../tools/mock-api/index.js';
import { SERVICE_ACTION_TIMEOUT_MS, withService } from '../../src/utils/serviceActions.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, openDialog } from './dialogHelpers.jsx';

const row = (status, extra = {}) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: null, ...extra,
});

// A backend whose start/stop answers only when release() is called.
async function open(route, overrides, options = {}) {
  const mock = createMockApi({ overrides, ...options });
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const posts = [];
  const api = {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    fetch: async (url, init) => {
      if (init?.method === 'POST') {
        posts.push(String(url));
        await Promise.race([held, new Promise((resolve, reject) => {
          init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        })]);
      }
      return mock.fetch(url, init);
    },
  };
  const view = await renderPage(route, { api });
  const finish = async () => {
    await act(async () => { release(); });
    await settle(api, { limitMs: 8000 });
  };
  return { api, posts, finish, ...view };
}

const tools = (services) => open('/tools', { 'GET /api/services': () => services });
const toggle = (container, name) => container.querySelector(`#svc-${name} input[type="checkbox"]`);
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const press = async (api, el) => {
  el.focus();
  await click(api, el);
};
const go = async (api, route) => {
  await act(async () => { window.location.hash = `#${route}`; });
  await settle(api);
};
const expectBusy = (el) => {
  expect(el.getAttribute('aria-busy')).toBe('true');
  expect(el.getAttribute('aria-disabled') === 'true' || el.disabled).toBe(true);
};
const groupHeader = (container, name) =>
  container.querySelector(`#svc-${name}`).closest('.service-group').querySelector('.service-group-header');

afterEach(() => { vi.useRealTimers(); });

describe('a pending start/stop', () => {
  it('survives collapsing and expanding the group', async () => {
    const { container, api, posts, finish } = await tools({ searxng: row('stopped') });
    const header = groupHeader(container, 'searxng');
    await press(api, toggle(container, 'searxng'));
    await click(api, header);
    await click(api, header);
    const el = toggle(container, 'searxng');
    expectBusy(el);
    await press(api, el);
    expect(posts).toEqual(['/api/services/searxng/start']);
    await finish();
    expect(toggle(container, 'searxng').hasAttribute('aria-busy')).toBe(false);
    expect(toggle(container, 'searxng').disabled).toBe(false);
  });

  it('survives leaving the Tools page and coming back', async () => {
    const { container, api, posts, finish } = await tools({ searxng: row('running') });
    await press(api, toggle(container, 'searxng'));
    await answer(api, 'Stop');
    await go(api, '/help');
    await go(api, '/tools');
    const el = toggle(container, 'searxng');
    expectBusy(el);
    await press(api, el);
    expect(openDialog()).toBeNull();
    expect(posts).toEqual(['/api/services/searxng/stop']);
    await finish();
  });

  it('keeps focus on a remounted switch of an opted-out service when it ends', async () => {
    const services = { openhands: row('running', { disabled_reason: 'opted out' }) };
    const { container, api, finish } = await tools(services);
    await press(api, toggle(container, 'openhands'));
    await answer(api, 'Stop');
    const header = groupHeader(container, 'openhands');
    await click(api, header);
    await click(api, header);
    const el = toggle(container, 'openhands');
    el.focus();
    services.openhands = row('stopped', { disabled_reason: 'opted out' });
    await finish();
    expect(document.activeElement).toBe(el);
    expect(el.disabled).toBe(false);
  });

  it('is busy on the Expose button after leaving and coming back', async () => {
    const { container, api, posts, finish } = await open('/expose', {
      'GET /api/services': () => ({ 'mcp-fetch': row('stopped') }),
    });
    const button = () => within(container).getByRole('button', { name: 'mcp-fetch running' });
    await click(api, button());
    await go(api, '/help');
    await go(api, '/expose');
    expectBusy(button());
    await click(api, button());
    expect(posts).toEqual(['/api/services/mcp-fetch/start']);
    await finish();
    expect(button().disabled).toBe(false);
    expect(button().getAttribute('aria-disabled')).toBeNull();
  });

  it('holds a restart from the Models tab, also against the Tools page', async () => {
    const { container, api, posts, finish } = await open('/resources?tab=models', {
      'GET /api/services': () => ({
        'vllm-pair-a': row('running'), 'vllm-pair-b': row('running'), 'vllm-4gpu': row('running'),
      }),
    }, { activeProfile: 'inference-pair-a' });   // the API stops pair-a only in its loadout
    const restart = () => container.querySelector('.restart-btn');
    const svc = restart().getAttribute('title').replace('Restart ', '');
    await click(api, restart());
    await answer(api, 'Restart');
    await go(api, '/tools');
    expectBusy(toggle(container, svc));
    await go(api, '/resources?tab=models');
    expect(restart().disabled).toBe(true);
    expect(restart().textContent).toBe('Stopping…');
    expect(posts).toEqual([`/api/services/${svc}/stop`]);
    await finish();
    await act(async () => { await new Promise((r) => setTimeout(r, 1100)); });
    await settle(api);
    expect(posts).toEqual([`/api/services/${svc}/stop`, `/api/services/${svc}/start`]);
    expect(restart().disabled).toBe(false);
  });

  it('is released, with a message, when the server never answers', async () => {
    fakePollTimers();
    const { container, api, posts } = await tools({ searxng: row('stopped') });
    await press(api, toggle(container, 'searxng'));
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS); });
    await settle(api);
    expect(within(container).getByRole('alert').textContent).toContain('no answer after 11 minutes');
    expect(toggle(container, 'searxng').hasAttribute('aria-busy')).toBe(false);
    await press(api, toggle(container, 'searxng'));
    expect(posts).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS); });
    await settle(api);
  });
});

describe('an action started without the switch taking focus', () => {
  // A label click in Safari and macOS Firefox.
  it('leaves an opted-out switch disabled once stopped', async () => {
    const services = { openhands: row('running', { disabled_reason: 'opted out' }) };
    const { container, api, finish } = await tools(services);
    const el = toggle(container, 'openhands');
    await click(api, el);
    await answer(api, 'Stop');
    expect(document.activeElement).not.toBe(el);
    services.openhands = row('stopped', { disabled_reason: 'opted out' });
    await finish();
    expect(el.disabled).toBe(true);
    expect(el.hasAttribute('aria-disabled')).toBe(false);
  });
});

describe('withService', () => {
  it('refuses a second action on a service until the first has ended, even if it failed', async () => {
    let fail;
    const first = withService('a', () => new Promise((resolve, reject) => { fail = reject; }));
    const second = vi.fn();
    expect(await withService('a', second)).toBe(false);
    expect(second).not.toHaveBeenCalled();
    expect(await withService('b', async () => {})).toBe(true);
    fail(new Error('boom'));
    await expect(first).rejects.toThrow('boom');
    expect(await withService('a', async () => {})).toBe(true);
  });
});
