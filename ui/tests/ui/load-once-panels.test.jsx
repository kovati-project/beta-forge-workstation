// The #287 follow-up: panels that loaded once get a Refresh control and drop
// answers that arrive after unmount or after a newer load; Expose reads the
// app's /api/services poll instead of fetching it again; pages load lazily;
// Help sections are routes.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, renderHook, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { startPoll } from '../../src/utils/poll.js';
import { useRefreshable } from '../../src/hooks/useRefreshable.js';

afterEach(() => {
  vi.useRealTimers();
  delete document.visibilityState;
});

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const setVisibility = (value) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
  document.dispatchEvent(new Event('visibilitychange'));
};
const refreshButton = (container, what) => within(container).getByRole('button', { name: `Refresh ${what}` });

describe('useRefreshable', () => {
  it('drops an answer that arrives after unmount', async () => {
    const gate = deferred();
    const seen = [];
    const { unmount } = renderHook(() => useRefreshable(async (isCurrent) => {
      await gate.promise;
      seen.push(isCurrent());
    }));
    unmount();
    await act(async () => { gate.resolve(); await gate.promise; });
    expect(seen).toEqual([false]);
  });

  it('drops an older answer once a newer load has started', async () => {
    const gates = [];
    const seen = [];
    const { result } = renderHook(() => useRefreshable(async (isCurrent) => {
      const g = deferred();
      gates.push(g);
      await g.promise;
      seen.push([gates.indexOf(g), isCurrent()]);
    }));
    let reloading;
    act(() => { reloading = result.current.reload(); });
    expect(result.current.refreshing).toBe(true);
    await act(async () => { gates[1].resolve(); await reloading; });
    await act(async () => { gates[0].resolve(); await gates[0].promise; });
    expect(seen).toEqual([[1, true], [0, false]]);
    expect(result.current.refreshing).toBe(false);
  });
});

describe('startPoll poke()', () => {
  it('resolves once a poll started after it has ended', async () => {
    const gates = [];
    const tick = vi.fn(() => { const g = deferred(); gates.push(g); return g.promise; });
    const poller = startPoll(tick, 60000);
    let done = false;
    const poked = poller.poke().then(() => { done = true; });
    gates[0].resolve();                              // the poll that was already running
    await new Promise((r) => setTimeout(r, 0));
    expect(done).toBe(false);
    expect(tick).toHaveBeenCalledTimes(2);           // the poke's own poll
    gates[1].resolve();
    await poked;
    expect(done).toBe(true);
    poller.stop();
  });
});

describe('Settings panels: Refresh and stale answers', () => {
  const cases = [
    ['secrets', '/api/secrets', () => ({ secrets: [{ ...d.secrets().secrets[0], key: 'NEW_SECRET_KEY' }] }), 'NEW_SECRET_KEY'],
    ['network status', '/api/network', () => ({ ...d.network(), caddy_running: true, caddy_status: 'restarting-now' }), 'restarting-now'],
    ['auth status', '/api/auth/status', () => ({ ...d.authStatus(), port: 9123 }), '9123'],
    ['configuration', '/api/config', () => ({ config: [{ ...d.config().config[1], key: 'NEW_CONFIG_KEY' }] }), 'NEW_CONFIG_KEY'],
    ['image list', '/api/stack/images', () => ({ images: [{ ...d.stackImages().images[0], service: 'new-service-x' }] }), 'new-service-x'],
  ];

  it.each(cases)('Refresh %s asks %s again and shows the answer', async (what, path, next, marker) => {
    let answer = null;
    const original = {
      '/api/secrets': d.secrets, '/api/network': d.network, '/api/auth/status': d.authStatus,
      '/api/config': d.config, '/api/stack/images': d.stackImages,
    }[path];
    const { container, api } = await renderPage('/settings', {
      overrides: { [`GET ${path}`]: () => (answer ? answer() : original()) },
    });
    const before = api.callsTo(path).length;
    expect(pageText(container)).not.toMatch(marker);
    answer = next;
    await click(api, refreshButton(container, what));
    expect(api.callsTo(path).length).toBe(before + 1);
    expect(pageText(container)).toMatch(marker);
  });

  it('Network polls every 30 s (not while the tab is hidden), and a slow poll answer cannot replace a newer Refresh', async () => {
    fakePollTimers();
    const gate = deferred();
    let n = 0;
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'GET /api/network': () => {
          n += 1;
          if (n === 2) return gate.promise.then(() => ({ ...d.network(), caddy_status: 'old-poll-answer' }));
          if (n >= 3) return { ...d.network(), caddy_status: 'newer-refresh-answer' };
          return d.network();
        },
      },
    });
    expect(api.callsTo('/api/network')).toHaveLength(1);
    await advance(30000);
    expect(api.callsTo('/api/network')).toHaveLength(2);       // the poll, held at the gate
    await act(async () => { fireEvent.click(refreshButton(container, 'network status')); });
    await settle(api, { held: 1 });                            // the poll is still at the gate
    expect(pageText(container)).toMatch('newer-refresh-answer');
    await act(async () => { gate.resolve(); });
    await settle(api);
    expect(pageText(container)).toMatch('newer-refresh-answer');
    expect(pageText(container)).not.toMatch('old-poll-answer');

    setVisibility('hidden');
    const hiddenAt = api.callsTo('/api/network').length;
    await advance(120000);
    expect(api.callsTo('/api/network')).toHaveLength(hiddenAt);
  });
});

describe('Admin and API keys: Refresh', () => {
  it('Admin: Refresh loads every section again', async () => {
    const { container, api } = await renderPage('/admin');
    const before = ['/api/admin/status', '/api/admin/users', '/api/keys'].map((p) => api.callsTo(p).length);
    await click(api, refreshButton(container, 'admin data'));
    const after = ['/api/admin/status', '/api/admin/users', '/api/keys'].map((p) => api.callsTo(p).length);
    expect(after).toEqual(before.map((c) => c + 1));
  });

  it('Expose > API keys: Refresh asks /api/keys again and keeps the list on screen', async () => {
    let extra = false;
    const { container, api } = await renderPage('/expose', {
      overrides: { 'GET /api/keys': () => (extra ? { keys: [...d.keys().keys, { ...d.keys().keys[1], name: 'fresh-key' }], count: 4 } : d.keys()) },
    });
    expect(pageText(container)).not.toMatch('fresh-key');
    extra = true;
    await click(api, refreshButton(container, 'API keys'));
    expect(pageText(container)).toMatch('fresh-key');
    expect(pageText(container)).toMatch('laptop-kasem');
  });
});

describe('Expose reads the app\'s /api/services poll', () => {
  it('opening Expose sends one /api/services request, not one per panel', async () => {
    const { api } = await renderPage('/expose');
    expect(api.callsTo('/api/services')).toHaveLength(1);
  });

  it('the panels follow the shared poll', async () => {
    fakePollTimers();
    let running = false;
    const services = () => {
      const s = d.services();
      s['mcp-fetch'] = { ...s['mcp-fetch'], status: running ? 'running' : 'stopped' };
      return s;
    };
    const { container, api } = await renderPage('/expose', { overrides: { 'GET /api/services': services } });
    const card = () => [...container.querySelectorAll('.mcp-card')].find((c) => c.textContent.includes('mcp-fetch'));
    expect(card().querySelector('.toggle-btn').getAttribute('aria-pressed')).toBe('false');
    running = true;
    await advance(10000);
    await settle(api);
    expect(card().querySelector('.toggle-btn').getAttribute('aria-pressed')).toBe('true');
    expect(api.callsTo('/api/services')).toHaveLength(2);
  });

  it('a start re-reads the list through the poll and shows the new status', async () => {
    let started = false;
    const services = () => {
      const s = d.services();
      s['mcp-fetch'] = { ...s['mcp-fetch'], status: started ? 'running' : 'stopped' };
      return s;
    };
    const { container, api } = await renderPage('/expose', {
      overrides: {
        'GET /api/services': services,
        'POST /api/services/mcp-fetch/start': () => { started = true; return { status: 'started' }; },
      },
    });
    const card = () => [...container.querySelectorAll('.mcp-card')].find((c) => c.textContent.includes('mcp-fetch'));
    const before = api.callsTo('/api/services').length;
    await click(api, card().querySelector('.toggle-btn'));
    expect(api.callsTo('/api/services').length).toBe(before + 1);
    expect(card().querySelector('.toggle-btn').getAttribute('aria-pressed')).toBe('true');
  });

  it('a failed poll keeps the last list and says so', async () => {
    fakePollTimers();
    let fail = false;
    const { container, api } = await renderPage('/expose', {
      overrides: { 'GET /api/services': () => (fail ? { __reply: true, status: 500, body: { detail: 'docker down' } } : d.services()) },
    });
    fail = true;
    await advance(10000);
    await settle(api);
    expect(container.querySelectorAll('.mcp-card')).toHaveLength(4);
    expect(pageText(container)).toMatch(/docker down\. Showing the last list received/);
  });
});

describe('Pages load lazily', () => {
  it('App.jsx imports no page eagerly except the Dashboard', () => {
    const src = readFileSync(join(process.cwd(), 'src/App.jsx'), 'utf8');
    const eager = [...src.matchAll(/^import .* from '\.\/pages\/(\w+)'/gm)].map((m) => m[1]);
    expect(eager).toEqual(['Dashboard']);
    expect(src).toMatch(/lazy\(/);
  });

  it('a lazily loaded page renders after its chunk loads', async () => {
    const { container } = await renderPage('/operations');
    expect(container.querySelector('.page-loading')).toBeNull();
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Operations');
  });
});

describe('Log viewer filter', () => {
  it('says that /regex/ is the regular-expression syntax', async () => {
    const { container } = await renderPage('/monitor/logs');
    const input = within(container).getByPlaceholderText('grep: text or /regex/');
    expect(input.getAttribute('title')).toMatch(/\/pattern\/ for a regular expression/);
  });
});
