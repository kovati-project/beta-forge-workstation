// The image update runs as a job on the server: a page opened while it runs
// follows it, one opened after it ended gets its result, and a lost connection
// does not end it. Nothing but a result the server gave is shown as one.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const PG = 'postgres holds a database, so it was not recreated: run X';
const MANUAL = `Manual update needed: ${PG}`;
const PAGES = { Operations: '/operations', Settings: '/settings' };
const NOT_KNOWN = 'The result of the image update is not known';

// Each test's runs have their own start time: the tab remembers what it has shown.
let runs = 0;
const nextRun = () => { runs += 1; return `2026-12-27T10:00:${String(runs).padStart(2, '0')}+00:00`; };

const job = (started, status, log, finished = new Date()) => ({
  status, started, finished: status === 'running' ? null : finished.toISOString(), rc: null,
  result: status === 'running' ? null : log[log.length - 1], lines: log.length, log,
});

// An update stream that says what and when the test wants.
function stream(started) {
  let controller;
  const body = new ReadableStream({ start: (c) => { controller = c; } });
  const push = async (api, lines) => {
    await act(async () => {
      lines.forEach((line) => controller.enqueue(new TextEncoder().encode(`data: ${line}\n\n`)));
    });
    await settle(api);
  };
  return {
    response: new Response(body, { headers: { 'Content-Type': 'text/event-stream', 'X-Job-Started': started } }),
    send: (api, ...lines) => push(api, lines),
    end: async (api, ...lines) => {
      await push(api, lines);
      await act(async () => { controller.close(); });
      await settle(api);
    },
    drop: async (api) => {
      await act(async () => { controller.error(new TypeError('network error')); });
      await settle(api);
    },
  };
}

// The server's side of /api/stack/update: its job, the streams it hands out in
// turn and whether it can be reached. Everything else is the mock API's.
async function render(server = {}) {
  const view = await renderPage('/help');
  Object.assign(server, { job: null, down: false, streams: [], asked: [], ...server });
  const { fetch } = window;
  window.fetch = globalThis.fetch = async (url, init) => {
    const path = String(url);
    if (!path.startsWith('/api/stack/update')) return fetch(url, init);
    server.asked.push(`${init?.method ?? 'GET'} ${path.split('?')[0]}`);
    if (server.down) throw new TypeError('Failed to fetch');
    if (path.startsWith('/api/stack/update/job?')) {
      return new Response(JSON.stringify({ job: server.job }), { headers: { 'Content-Type': 'application/json' } });
    }
    return server.streams.shift().response;
  };
  return { ...view, server };
}

const go = async (api, path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api);
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const show = async (api, page) => {
  await go(api, PAGES[page]);
  if (page === 'Operations') await click(api, screen.getByRole('tab', { name: 'Maintenance' }));
};
const button = () => screen.getByRole('button', { name: /Update Images|Updating/ });
const main = () => document.getElementById('main-content').textContent;
const alerts = () => [...document.querySelectorAll('#main-content [role="alert"]')].map((a) => a.textContent);
const tick = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};
const startOn = async (api, page) => {
  await show(api, page);
  await click(api, button());
  await answer(api, 'Update Images');
};

it.each(Object.keys(PAGES))('%s, opened while an update runs, follows it to its end', async (page) => {
  const started = nextRun();
  const run = stream(started);
  const { api, server } = await render({ job: job(started, 'running', []), streams: [run] });
  await show(api, page);
  expect(buttonState(button())).toBe('busy');
  await run.send(api, 'Pulling images from compose.yml...', 'Applying grafana');
  expect(main()).toContain('Applying grafana');
  // leaving and coming back attaches once
  await go(api, '/help');
  await show(api, page);
  expect(buttonState(button())).toBe('busy');
  await run.send(api, 'Applying n8n');
  expect(main()).toContain('Applying n8n');

  await run.end(api, 'Update complete');
  expect(buttonState(button())).toBe('ready');
  expect(main()).toContain(page === 'Settings' ? 'Update complete.' : 'Image update complete.');
  expect(server.asked.filter((a) => a === 'GET /api/stack/update/job/stream')).toHaveLength(1);
  expect(server.asked).not.toContain('POST /api/stack/update');
});

it.each(Object.keys(PAGES))('%s, opened after a success, shows it once', async (page) => {
  const { api } = await render({ job: job(nextRun(), 'success', ['Pulling images...', 'Update complete']) });
  await show(api, page);
  expect(buttonState(button())).toBe('ready');
  expect(main()).toMatch(/pdate complete \(finished at .+\)\./);
  expect(alerts()).toEqual([]);
  if (page === 'Settings') expect(document.querySelector('.update-progress').textContent).toContain('Pulling images...');
  await go(api, '/help');
  await show(api, page);
  expect(main()).not.toContain('pdate complete');
  expect(notices()).toEqual([]);
});

it('gives the date of a result from another day', async () => {
  const then = new Date(Date.now() - 3 * 24 * 3600 * 1000);
  const { api } = await render({ job: job(nextRun(), 'success', ['Update complete'], then) });
  await show(api, 'Settings');
  const date = then.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  expect(main()).toContain(`Update complete (finished at ${date}).`);
});

it.each(Object.keys(PAGES))('%s, opened after a failure, shows it and what to do by hand', async (page) => {
  const last = 'Update finished with 1 error(s): grafana: up failed (exit 1)';
  const { api } = await render({ job: job(nextRun(), 'fail', [MANUAL, last]) });
  await show(api, page);
  expect(alerts().join('|')).toContain(`${last} (finished at `);
  expect(screen.getAllByRole('listitem').filter((li) => li.textContent === PG)).toHaveLength(1);
  expect(main()).not.toContain('pdate complete');
});

it('does not show again the result this tab got from its own run', async () => {
  const started = nextRun();
  const run = stream(started);
  const { api, server } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  server.job = job(started, 'success', ['Update complete']);
  await run.end(api, 'Update complete');
  expect(main()).toContain('Update complete.');
  await show(api, 'Operations');
  expect(main()).not.toContain('pdate complete');
});

it.each(['drops', 'ends without a result'])(
  'follows the update again when its stream %s', async (how) => {
    const started = nextRun();
    const first = stream(started);
    const again = stream(started);
    const { api, server } = await render({ streams: [first, again] });
    fakePollTimers();
    await startOn(api, 'Settings');
    await first.send(api, 'Applying caddy last');
    server.job = job(started, 'running', []);
    await (how === 'drops' ? first.drop(api) : first.end(api));
    expect(buttonState(button())).toBe('busy');
    expect(main()).toContain('connection lost');
    expect(alerts()).toEqual([]);

    await tick(api, 2500);
    await again.send(api, 'Applying caddy last', '✓ caddy is up to date');
    expect(main()).not.toContain('connection lost');
    // the replay replaces what was there
    expect(main().split('Applying caddy last')).toHaveLength(2);
    await again.end(api, 'Update complete');
    expect(buttonState(button())).toBe('ready');
    expect(main()).toContain('Update complete.');
    expect(alerts()).toEqual([]);
    expect(server.asked.filter((a) => a === 'POST /api/stack/update')).toHaveLength(1);
  },
);

it('takes the result from the server once it can be reached again', async () => {
  const started = nextRun();
  const run = stream(started);
  const { api, server } = await render({ streams: [run] });
  fakePollTimers();
  await startOn(api, 'Operations');
  server.down = true;
  await run.drop(api);
  await tick(api, 6000);
  expect(buttonState(button())).toBe('busy');
  server.job = job(started, 'success', ['Applying caddy last', 'Update complete']);
  server.down = false;
  await tick(api, 2500);
  expect(buttonState(button())).toBe('ready');
  expect(main()).toContain('Image update complete.');
});

it.each([
  ['the server has no run any more', null],
  ['the server has another run', job('2026-12-27T11:00:00+00:00', 'success', ['Update complete'])],
])('claims no result when %s', async (_, after) => {
  const run = stream(nextRun());
  const { api, server } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  await run.send(api, 'Applying grafana');
  server.job = after;
  await run.drop(api);
  expect(buttonState(button())).toBe('ready');
  expect(alerts()).toEqual([expect.stringContaining(NOT_KNOWN)]);
  expect(main()).not.toContain('Update complete');
});

it('says that the result is not known also when no page shows the update', async () => {
  const run = stream(nextRun());
  const { api } = await render({ streams: [run] });
  await startOn(api, 'Operations');
  await go(api, '/help');
  await run.drop(api);
  expect(notices()).toEqual([expect.stringMatching(`^${NOT_KNOWN}`)]);
});

it('gives up on a server it cannot reach, without saying how the update went', async () => {
  const run = stream(nextRun());
  const { api, server } = await render({ streams: [run] });
  fakePollTimers();
  await startOn(api, 'Settings');
  server.down = true;
  await run.drop(api);
  await tick(api, 130 * 1000);
  expect(buttonState(button())).toBe('ready');
  expect(alerts()).toEqual([expect.stringContaining('may still be running. Reload the page')]);
  expect(main()).not.toContain('Update complete');
});
