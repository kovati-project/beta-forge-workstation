// Resources > Storage, a storage item and Expose > External Access load once:
// each has Refresh to load again, and after a failed load the same control is
// Retry. What is on screen stays there while a Refresh runs.
import { act, fireEvent, screen, within } from '@testing-library/react';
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
    expect(refreshing.getAttribute('aria-disabled')).toBe('true');
    expect(refreshing.disabled).toBe(false);
    expect(refreshing.getAttribute('aria-busy')).toBe('true');
    expect(pageText(tab(container))).toMatch(/datasets/);
    expect(pageText(tab(container))).not.toMatch(/Loading storage data/);
    held.resolve(d.storageSummary());
    await settle(api);
    expect(button(tab(container), 'Refresh storage').hasAttribute('aria-disabled')).toBe(false);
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
  it('reads Retrying… while a Retry runs', async () => {
    let held = null;
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { [SUMMARY]: () => (held ? held.promise : reply(500, { detail: 'backend down' })) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Retry storage')); });
    await settle(api, { held: 1 });
    const retrying = button(tab(container), 'Retry storage');
    expect(retrying.textContent).toBe('Retrying…');
    expect(retrying.getAttribute('aria-disabled')).toBe('true');
    expect(retrying.disabled).toBe(false);
    expect(retrying.getAttribute('aria-busy')).toBe('true');
    held.resolve(d.storageSummary());
    await settle(api);
    expect(button(tab(container), 'Refresh storage').textContent).toBe('Refresh');
  });

  it('a failure on opening the tab is page content, not an alert', async () => {
    const summary = switchable(() => d.storageSummary());
    summary.down = true;
    const { container } = await renderPage('/resources?tab=storage', { overrides: { [SUMMARY]: summary.answer } });
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
  });

  it('announces a second identical failure again: a new element each time', async () => {
    const summary = switchable(() => d.storageSummary());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [SUMMARY]: summary.answer } });
    summary.down = true;
    await click(api, button(tab(container), 'Refresh storage'));
    const first = within(tab(container)).getByRole('alert');
    await click(api, button(tab(container), 'Retry storage'));
    const second = within(tab(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
    expect(first.isConnected).toBe(false);
  });

  it('a backup history that fails on a Refresh is an alert, announced again each time', async () => {
    const history = switchable(() => d.backupHistory());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [HISTORY]: history.answer } });
    history.down = true;
    await click(api, button(tab(container), 'Refresh storage'));
    const first = within(tab(container)).getByRole('alert');
    expect(first.textContent).toMatch(/backup history.*backend down/);
    await click(api, button(tab(container), 'Retry storage'));
    const second = within(tab(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
  });

  it('offers Retry when one source of the summary or the backup schedule could not be read, and says so on a Refresh', async () => {
    const summary = switchable(() => d.storageSummary(), () => ({ ...d.storageSummary(), errors: { minio: 'MinIO unavailable' } }));
    const config = switchable(() => d.backupConfig(), () => reply(503, { detail: 'systemctl failed' }));
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { [SUMMARY]: summary.answer, 'GET /api/backup/config': config.answer },
    });
    summary.down = true;
    await click(api, button(tab(container), 'Refresh storage'));
    expect(within(tab(container)).getByRole('alert').textContent).toMatch(/MinIO collections.*MinIO unavailable/);
    expect(button(tab(container), 'Retry storage')).toBeTruthy();

    summary.down = false;
    config.down = true;
    await click(api, button(tab(container), 'Retry storage'));
    expect(within(tab(container)).getByRole('alert').textContent).toMatch(/Unavailable: systemctl failed/);
    expect(button(tab(container), 'Retry storage')).toBeTruthy();

    config.down = false;
    await click(api, button(tab(container), 'Retry storage'));
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
    expect(button(tab(container), 'Refresh storage')).toBeTruthy();
  });
});

describe('Resources > Storage: a backup run and a Refresh', () => {
  const SUMMARY = 'GET /api/storage/summary';
  const HISTORY = 'GET /api/backup/history';
  const tab = (container) => container.querySelector('.storage-tab');
  const dates = (container) => [...tab(container).querySelectorAll('.backups-table tbody tr td:first-child')]
    .map((td) => td.textContent);
  const runs = (...when) => ({ backups: when.map((date) => ({ ...d.backupHistory().backups[0], date })) });
  const runBackup = async (api) => {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Run Backup Now' })); });
    await click(api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }));
  };

  it('a slow Refresh that asked before a run ended does not put back the history from before it', async () => {
    let history = runs('before');
    let held = null;
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: {
        [SUMMARY]: () => (held ? held.promise : d.storageSummary()),
        [HISTORY]: () => history,
      },
    });
    expect(dates(container)).toEqual(['before']);

    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh storage')); });
    await settle(api, { held: 1 }); // the history has answered; the summary has not
    history = runs('the new run', 'before');
    await runBackup(api);
    await settle(api, { held: 1 });
    expect(dates(container)).toEqual(['the new run', 'before']);

    held.resolve(d.storageSummary());
    await settle(api);
    expect(dates(container)).toEqual(['the new run', 'before']);
  });

  it('the reload after a run does not replace the history of a Refresh that asked later', async () => {
    // GET /api/backup/history, in the order asked: the tab opening, the run
    // reading its own result, the tab's reload after the run (held, then
    // answered last), the Refresh.
    const late = deferred();
    const answers = [() => runs('before'), () => runs('before'), () => late.promise, () => runs('newer', 'before')];
    let asked = 0;
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { [HISTORY]: () => answers[Math.min(asked++, answers.length - 1)]() },
    });
    await runBackup(api);
    await settle(api, { held: 1 }); // the reload after the run is waiting
    expect(asked).toBe(3);
    await click(api, button(tab(container), 'Refresh storage'));
    expect(asked).toBe(4);
    expect(dates(container)).toEqual(['newer', 'before']);

    late.resolve(runs('older'));
    await settle(api);
    expect(dates(container)).toEqual(['newer', 'before']);
  });

  it('a history that fails after a run is an alert, announced again after the next run', async () => {
    const history = switchable(() => d.backupHistory());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [HISTORY]: history.answer } });
    history.down = true;
    await runBackup(api);
    const first = within(tab(container)).getByRole('alert');
    expect(first.textContent).toMatch(/backup history.*backend down/);
    await runBackup(api);
    const second = within(tab(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
  });

  it('a failed Refresh is not announced again after opening an item and going Back', async () => {
    const history = switchable(() => d.backupHistory());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [HISTORY]: history.answer } });
    history.down = true;
    await click(api, button(tab(container), 'Refresh storage'));
    expect(within(tab(container)).getByRole('alert')).toBeTruthy();

    await click(api, screen.getByRole('button', { name: 'Open datasets' }));
    await click(api, screen.getByRole('button', { name: '← Storage' }));
    expect(pageText(tab(container))).toMatch(/Unavailable: backup history/);
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
  });

  it('a history that failed after a run is not announced again after opening an item and going Back', async () => {
    const history = switchable(() => d.backupHistory());
    const { container, api } = await renderPage('/resources?tab=storage', { overrides: { [HISTORY]: history.answer } });
    history.down = true;
    await runBackup(api);
    expect(within(tab(container)).getByRole('alert').textContent).toMatch(/backup history/);

    await click(api, screen.getByRole('button', { name: 'Open datasets' }));
    await click(api, screen.getByRole('button', { name: '← Storage' }));
    expect(pageText(tab(container))).toMatch(/Unavailable: backup history/);
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
  });

  it('a Refresh that fails while an item is open is not announced on coming Back', async () => {
    let held = null;
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { [HISTORY]: () => (held ? held.promise : d.backupHistory()) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh storage')); });
    await settle(api, { held: 1 });
    await click(api, screen.getByRole('button', { name: 'Open datasets' }));
    held.resolve(reply(500, { detail: 'backend down' }));
    await settle(api);
    await click(api, screen.getByRole('button', { name: '← Storage' }));
    expect(pageText(tab(container))).toMatch(/Unavailable: backup history/);
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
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
  it('reads Retrying… while a Retry runs', async () => {
    let held = null;
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [DETAIL]: () => (held ? held.promise : reply(500, { detail: 'scan failed' })) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(detail(container), 'Retry MinIO datasets')); });
    await settle(api, { held: 1 });
    expect(button(detail(container), 'Retry MinIO datasets').textContent).toBe('Retrying…');
    held.resolve(answer('first.jsonl')());
    await settle(api);
    expect(detail(container).textContent).toContain('first.jsonl');
  });

  it('announces a second identical failure again: a new element each time', async () => {
    const item = switchable(answer('first.jsonl'), () => reply(500, { detail: 'scan failed' }));
    const { container, api } = await renderPage(ROUTE, { overrides: { [DETAIL]: item.answer } });
    item.down = true;
    await click(api, button(detail(container), 'Refresh MinIO datasets'));
    const first = within(detail(container)).getByRole('alert');
    await click(api, button(detail(container), 'Retry MinIO datasets'));
    const second = within(detail(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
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
    expect(button(section(container), 'Refresh Caddy routes').hasAttribute('aria-disabled')).toBe(false);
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
  it('reads Retrying… while a Retry runs', async () => {
    let held = null;
    const { container, api } = await renderPage('/expose', {
      overrides: { [NETWORK]: () => (held ? held.promise : reply(503, { detail: 'down' })) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(section(container), 'Retry Caddy routes')); });
    await settle(api, { held: 1 });
    expect(button(section(container), 'Retry Caddy routes').textContent).toBe('Retrying…');
    held.resolve(d.network());
    await settle(api);
    expect(hosts(container)).toHaveLength(3);
  });

  it('a failure on opening the page is page content, not an alert', async () => {
    const { container } = await renderPage('/expose', { overrides: { [NETWORK]: () => reply(503, { detail: 'down' }) } });
    expect(pageText(section(container))).toMatch(/Unavailable: Caddy routes/);
    expect(within(section(container)).queryByRole('alert')).toBeNull();
  });

  it('announces a second identical failure again: a new element each time', async () => {
    const network = switchable(() => d.network(), () => reply(503, { detail: 'down' }));
    const { container, api } = await renderPage('/expose', { overrides: { [NETWORK]: network.answer } });
    network.down = true;
    await click(api, button(section(container), 'Refresh Caddy routes'));
    const first = within(section(container)).getByRole('alert');
    await click(api, button(section(container), 'Retry Caddy routes'));
    const second = within(section(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
  });
});
