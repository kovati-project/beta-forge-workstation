// Resources > Storage, a storage item and Expose > External Access load once:
// each has Refresh to load again, and after a failed load the same control is
// Retry. What is on screen stays there while a Refresh runs.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { pageText, renderPage, settle } from './helpers.jsx';

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

// An answer that fails while `state.down` is set, and counts what it is asked.
const switchable = (ok, fail = () => reply(500, { detail: 'backend down' })) => {
  const state = { down: false, calls: 0 };
  state.answer = (req) => {
    state.calls += 1;
    return state.down ? fail(req) : ok(req);
  };
  return state;
};

const button = (el, name) => within(el).getByRole('button', { name });
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Resources > Storage', () => {
  const SUMMARY = 'GET /api/storage/summary';
  const HISTORY = 'GET /api/backup/history';
  const tab = (container) => container.querySelector('.storage-tab');

  it('Refresh loads the summary again and shows the new answer', async () => {
    let bucket = 'datasets';
    const summary = () => {
      const base = d.storageSummary();
      return { ...base, collections: { ...base.collections, minio: [{ ...base.collections.minio[0], name: bucket }] } };
    };
    const counted = switchable(summary);
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [SUMMARY]: counted.answer } });
    expect(pageText(tab(container))).toMatch(/datasets/);
    const before = counted.calls;

    bucket = 'renamed-bucket';
    await click(api, button(tab(container), 'Refresh storage'));
    expect(counted.calls).toBe(before + 1);
    expect(pageText(tab(container))).toMatch(/renamed-bucket/);
    expect(button(tab(container), 'Refresh storage').textContent).toBe('Refresh');
  });

  it('keeps the summary on screen while a Refresh runs', async () => {
    let held = null;
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { [SUMMARY]: () => (held ? held.promise : d.storageSummary()) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh storage')); });
    await settle(api, { held: 1 });
    const refreshing = button(tab(container), 'Refresh storage');
    expect(refreshing.textContent).toBe('Refreshing…');
    expect(refreshing.disabled).toBe(true);
    expect(refreshing.getAttribute('aria-busy')).toBe('true');
    expect(pageText(tab(container))).toMatch(/datasets/);
    expect(pageText(tab(container))).not.toMatch(/Loading storage data/);
    held.resolve(d.storageSummary());
    await settle(api);
    expect(button(tab(container), 'Refresh storage').disabled).toBe(false);
  });

  it('a failed load offers Retry, and Retry recovers', async () => {
    const summary = switchable(() => d.storageSummary());
    summary.down = true;
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [SUMMARY]: summary.answer } });
    expect(pageText(tab(container))).toMatch(/Unavailable: storage summary.*backend down/);
    expect(within(tab(container)).queryByRole('button', { name: 'Refresh storage' })).toBeNull();

    summary.down = false;
    await click(api, button(tab(container), 'Retry storage'));
    expect(pageText(tab(container))).not.toMatch(/Unavailable: storage summary/);
    expect(pageText(tab(container))).toMatch(/datasets/);
    expect(button(tab(container), 'Refresh storage').textContent).toBe('Refresh');
  });

  it('a Refresh that fails says so as an alert, then offers Retry', async () => {
    const summary = switchable(() => d.storageSummary());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [SUMMARY]: summary.answer } });
    summary.down = true;
    await click(api, button(tab(container), 'Refresh storage'));
    const alert = within(tab(container)).getByRole('alert');
    expect(alert.textContent).toMatch(/storage summary.*backend down/);
    expect(button(tab(container), 'Retry storage')).toBeTruthy();
  });

  it('a failed backup history offers Retry too', async () => {
    const history = switchable(() => d.backupHistory());
    history.down = true;
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [HISTORY]: history.answer } });
    expect(pageText(tab(container))).toMatch(/Unavailable: backup history/);

    history.down = false;
    await click(api, button(tab(container), 'Retry storage'));
    expect(pageText(tab(container))).not.toMatch(/Unavailable: backup history/);
    expect(pageText(tab(container))).toMatch(/2026-11-29 06:00/);
  });
});

describe('a storage item', () => {
  const DETAIL = 'GET /api/storage/detail';
  const ROUTE = '/resources?tab=storage&detail=minio:datasets';
  const detail = (container) => container.querySelector('.storage-detail');
  const answer = (object) => () => ({ ...d.storageDetail('minio', 'datasets'), items: [{ name: object }] });

  it('Refresh loads the item again and shows the new answer', async () => {
    let object = 'first.jsonl';
    const counted = switchable(() => answer(object)());
    const { container, api } = await renderPage(ROUTE, { overrides: { [DETAIL]: counted.answer } });
    expect(detail(container).textContent).toContain('first.jsonl');

    object = 'second.jsonl';
    await click(api, button(detail(container), 'Refresh MinIO datasets'));
    expect(counted.calls).toBe(2);
    expect(detail(container).textContent).toContain('second.jsonl');
    expect(detail(container).textContent).not.toContain('first.jsonl');
  });

  it('keeps the item on screen while a Refresh runs', async () => {
    let held = null;
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [DETAIL]: () => (held ? held.promise : answer('first.jsonl')()) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(detail(container), 'Refresh MinIO datasets')); });
    await settle(api, { held: 1 });
    expect(button(detail(container), 'Refresh MinIO datasets').textContent).toBe('Refreshing…');
    expect(detail(container).textContent).toContain('first.jsonl');
    expect(detail(container).textContent).not.toContain('Loading…');
    held.resolve(answer('second.jsonl')());
    await settle(api);
    expect(detail(container).textContent).toContain('second.jsonl');
  });

  it('a failed load offers Retry, and Retry recovers', async () => {
    const item = switchable(answer('first.jsonl'), () => reply(500, { detail: 'scan failed' }));
    item.down = true;
    const { container, api } = await renderPage(ROUTE, { overrides: { [DETAIL]: item.answer } });
    expect(detail(container).querySelector('.detail-error').textContent).toMatch(/scan failed/);

    item.down = false;
    await click(api, button(detail(container), 'Retry MinIO datasets'));
    expect(detail(container).querySelector('.detail-error')).toBeNull();
    expect(detail(container).textContent).toContain('first.jsonl');
    expect(button(detail(container), 'Refresh MinIO datasets')).toBeTruthy();
  });

  it('a Refresh that fails keeps the item and says why', async () => {
    const item = switchable(answer('first.jsonl'), () => reply(500, { detail: 'scan failed' }));
    const { container, api } = await renderPage(ROUTE, { overrides: { [DETAIL]: item.answer } });
    item.down = true;
    await click(api, button(detail(container), 'Refresh MinIO datasets'));
    expect(within(detail(container)).getByRole('alert').textContent).toMatch(/scan failed/);
    expect(detail(container).textContent).toContain('first.jsonl');
    expect(button(detail(container), 'Retry MinIO datasets')).toBeTruthy();
  });
});

describe('Expose > External Access', () => {
  const NETWORK = 'GET /api/network';
  const section = (container) => container.querySelector('.external-access-section');
  const hosts = (container) => [...section(container).querySelectorAll('.routes-table tbody .service-name')]
    .map((td) => td.textContent);

  it('Refresh loads the routes again and shows the new answer', async () => {
    let host = 'ai.local';
    const network = () => ({ ...d.network(), routes: [{ ...d.network().routes[0], hosts: [host] }] });
    const counted = switchable(network);
    const { container, api } = await renderPage('/expose', { overrides: { [NETWORK]: counted.answer } });
    expect(hosts(container)).toEqual(['ai.local']);
    const before = counted.calls;

    host = 'new.local';
    await click(api, button(section(container), 'Refresh Caddy routes'));
    expect(counted.calls).toBe(before + 1);
    expect(hosts(container)).toEqual(['new.local']);
  });

  it('keeps the routes on screen while a Refresh runs', async () => {
    let held = null;
    const { container, api } = await renderPage('/expose', {
      overrides: { [NETWORK]: () => (held ? held.promise : d.network()) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(section(container), 'Refresh Caddy routes')); });
    await settle(api, { held: 1 });
    expect(button(section(container), 'Refresh Caddy routes').textContent).toBe('Refreshing…');
    expect(hosts(container)).toHaveLength(3);
    expect(section(container).textContent).not.toMatch(/Loading routes/);
    held.resolve(d.network());
    await settle(api);
    expect(button(section(container), 'Refresh Caddy routes').disabled).toBe(false);
  });

  it('a failed load offers Retry, and Retry recovers', async () => {
    const network = switchable(() => d.network(), () => reply(503, { detail: 'down' }));
    network.down = true;
    const { container, api } = await renderPage('/expose', { overrides: { [NETWORK]: network.answer } });
    expect(pageText(section(container))).toMatch(/Unavailable: Caddy routes.*HTTP 503/);

    network.down = false;
    await click(api, button(section(container), 'Retry Caddy routes'));
    expect(pageText(section(container))).not.toMatch(/Unavailable: Caddy routes/);
    expect(hosts(container)).toHaveLength(3);
    expect(button(section(container), 'Refresh Caddy routes')).toBeTruthy();
  });

  it('a Refresh that fails says so as an alert, then offers Retry', async () => {
    const network = switchable(() => d.network(), () => reply(503, { detail: 'down' }));
    const { container, api } = await renderPage('/expose', { overrides: { [NETWORK]: network.answer } });
    network.down = true;
    await click(api, button(section(container), 'Refresh Caddy routes'));
    expect(within(section(container)).getByRole('alert').textContent).toMatch(/Caddy routes.*HTTP 503/);
    expect(button(section(container), 'Retry Caddy routes')).toBeTruthy();
  });
});
