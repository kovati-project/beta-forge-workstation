// The focused Tools switch keeps focus through a start/stop (a browser drops it
// to <body> when the control is disabled), and a loadout-managed switch says why
// it cannot be used.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockApi } from '../../tools/mock-api/index.js';
import { renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';

const row = (status, extra = {}) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: null, ...extra,
});
const REASON = 'openhands is listed in DISABLED_SERVICES in docker/.env';

// A backend whose start/stop answers only when release() is called.
async function openTools(services) {
  const mock = createMockApi({ overrides: { 'GET /api/services': () => services } });
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const posts = [];
  const api = {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    fetch: async (url, init) => {
      if (init?.method === 'POST') {
        posts.push(String(url));
        await held;
      }
      return mock.fetch(url, init);
    },
  };
  const view = await renderPage('/tools', { api });
  const finish = async () => {
    await act(async () => { release(); });
    await settle(api);
  };
  return { api, posts, finish, ...view };
}

const toggle = (container, name) => container.querySelector(`#svc-${name} input[type="checkbox"]`);
const press = async (api, el) => {
  el.focus();
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const expectBusy = (el) => {
  expect(document.activeElement).toBe(el);
  expect(el.disabled).toBe(false);
  expect(el.getAttribute('aria-disabled')).toBe('true');
  expect(el.getAttribute('aria-busy')).toBe('true');
};
const expectIdle = (el) => {
  expect(document.activeElement).toBe(el);
  expect(el.hasAttribute('aria-busy')).toBe(false);
};

describe('Tools switch focus', () => {
  it('stays on the switch during and after a start, which cannot be sent twice', async () => {
    const { container, api, posts, finish } = await openTools({ searxng: row('stopped') });
    const el = toggle(container, 'searxng');
    await press(api, el);
    expectBusy(el);
    await press(api, el);
    expect(posts).toEqual(['/api/services/searxng/start']);
    await finish();
    expectIdle(el);
    expect(el.hasAttribute('aria-disabled')).toBe(false);
  });

  it('returns to the switch after a confirmed stop', async () => {
    const { container, api, finish } = await openTools({ searxng: row('running') });
    const el = toggle(container, 'searxng');
    await press(api, el);
    await answer(api, 'Stop');
    expectBusy(el);
    await finish();
    expectIdle(el);
  });

  it('returns to the switch when the dialog is cancelled', async () => {
    const { container, api, posts } = await openTools({ searxng: row('running') });
    const el = toggle(container, 'searxng');
    await press(api, el);
    await answer(api, 'Cancel');
    expectIdle(el);
    expect(posts).toEqual([]);
  });

  // Stopping it makes the switch unavailable for good, under the user's focus.
  it('keeps focus on an opted-out service it stopped, until focus moves on', async () => {
    const services = { openhands: row('running', { disabled_reason: REASON }) };
    const { container, api, posts, finish } = await openTools(services);
    const el = toggle(container, 'openhands');
    await press(api, el);
    await answer(api, 'Stop');
    services.openhands = row('stopped', { disabled_reason: REASON });
    await finish();
    expectIdle(el);
    expect(el.getAttribute('aria-disabled')).toBe('true');
    await press(api, el);
    expect(posts).toEqual(['/api/services/openhands/stop']);
    await act(async () => { el.blur(); });
    expect(el.disabled).toBe(true);
  });

  it('describes a loadout-managed switch with the reason shown on the card', async () => {
    const { container } = await openTools({
      searxng: row('running', { managed_by_loadout: 'coding' }),
      openhands: row('stopped', { managed_by_loadout: 'coding', disabled_reason: REASON }),
    });
    const description = (name) => toggle(container, name).getAttribute('aria-describedby')
      ?.split(' ').map((id) => document.getElementById(id)?.textContent).join(' ');
    expect(description('searxng')).toBe('Managed by loadout coding. Switch loadout to change.');
    expect(description('openhands')).toContain(REASON);
    expect(description('openhands')).toContain('Managed by loadout coding');
    expect(toggle(container, 'searxng').disabled).toBe(true);
  });
});
