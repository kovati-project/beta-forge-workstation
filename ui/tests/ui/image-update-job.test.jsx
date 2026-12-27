// The image update runs as a job on the server: a page opened while it runs
// follows it, one opened after it ended gets its result, and a lost connection
// does not end it. Nothing but a result the server gave is shown as one.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

const PG = 'postgres holds a database, so it was not recreated: run X';
const MANUAL = `Manual update needed: ${PG}`;
const PAGES = { Operations: '/operations', Settings: '/settings' };
const SHOWN_KEY = 'stack_update_shown';
const BUSY = 'A stack update or rollback is already running; try again when it finishes';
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
    // no `started`: a stream that started no run
    response: new Response(body, {
      headers: { 'Content-Type': 'text/event-stream', ...(started && { 'X-Job-Started': started }) },
    }),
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
// turn, whether it can be reached and, with `post`, another answer to the start.
// Everything else is the mock API's.
async function render(server = {}) {
  const view = await renderPage('/help');
  Object.assign(server, { job: null, down: false, post: null, streams: [], asked: [], ...server });
  const { fetch } = window;
  window.fetch = globalThis.fetch = async (url, init) => {
    const path = String(url);
    if (!path.startsWith('/api/stack/update')) return fetch(url, init);
    server.asked.push(`${init?.method ?? 'GET'} ${path.split('?')[0]}`);
    if (server.down) throw new TypeError('Failed to fetch');
    if (path.startsWith('/api/stack/update/job?')) {
      await server.held;
      return new Response(JSON.stringify({ job: server.job }), { headers: { 'Content-Type': 'application/json' } });
    }
    if (init?.method === 'POST' && server.post) return server.post();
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
const log = () => document.querySelector('.update-progress').textContent;
const busyRefusal = () => new Response(JSON.stringify({ detail: { message: BUSY, code: 'busy' } }),
  { status: 409, headers: { 'Content-Type': 'application/json' } });
const unanswered = () => { throw new TypeError('Failed to fetch'); };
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
    expect(log().split('Applying caddy last')).toHaveLength(2);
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

it('keeps in the tab which result it has shown', async () => {
  const started = nextRun();
  const { api } = await render({ job: job(started, 'success', ['Update complete']) });
  await show(api, 'Settings');
  expect(main()).toContain('Update complete (finished at');
  expect(window.sessionStorage.getItem(SHOWN_KEY)).toBe(started);
});

it('does not show a result again after a reload of the tab', async () => {
  const started = nextRun();
  // what the page before the reload left behind
  window.sessionStorage.setItem(SHOWN_KEY, started);
  const { api } = await render({ job: job(started, 'fail', ['Update finished with 1 error(s): x']) });
  await show(api, 'Settings');
  expect(alerts()).toEqual([]);
  expect(main()).not.toContain('Update finished');
});

it('still shows a result once when the tab has no storage', async () => {
  const { getItem, setItem } = Storage.prototype;
  const blocked = (real) => function call(...args) {
    if (this === window.sessionStorage) throw new DOMException('blocked', 'SecurityError');
    return real.apply(this, args);
  };
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked(getItem));
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked(setItem));
  const { api } = await render({ job: job(nextRun(), 'success', ['Update complete']) });
  await show(api, 'Settings');
  expect(main()).toContain('Update complete (finished at');
  await go(api, '/help');
  await show(api, 'Settings');
  expect(main()).not.toContain('Update complete');
});

it('a success nobody has seen yet is not marked as shown', async () => {
  const started = nextRun();
  const run = stream(started);
  const { api } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  await go(api, '/help');
  await run.end(api, 'Update complete');
  expect(window.sessionStorage.getItem(SHOWN_KEY)).toBeNull();
  await show(api, 'Settings');
  expect(main()).toContain('Update complete (finished at');
  expect(window.sessionStorage.getItem(SHOWN_KEY)).toBe(started);
});

it('a failure said in a notice is marked as shown', async () => {
  const started = nextRun();
  const run = stream(started);
  const { api } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  await go(api, '/help');
  await run.end(api, 'Update finished with 1 error(s): x');
  expect(notices()).toHaveLength(1);
  expect(window.sessionStorage.getItem(SHOWN_KEY)).toBe(started);
});

it.each(Object.keys(PAGES))('%s, a start that gets no answer follows the update that runs', async (page) => {
  const started = nextRun();
  const run = stream(started);
  const server = { streams: [run] };
  server.post = () => { server.job = job(started, 'running', []); unanswered(); };
  const { api } = await render(server);
  await startOn(api, page);
  await run.send(api, 'Applying grafana');
  expect(buttonState(button())).toBe('busy');
  expect(main()).toContain('Applying grafana');
  expect(alerts()).toEqual([]);
  await run.end(api, 'Update complete');
  expect(main()).toContain(page === 'Settings' ? 'Update complete.' : 'Image update complete.');
  expect(alerts()).toEqual([]);
});

it.each(Object.keys(PAGES))('%s, a start that gets no answer from an unreachable server is not called failed', async (page) => {
  const server = {};
  server.post = () => { server.down = true; unanswered(); };
  const { api } = await render(server);
  await startOn(api, page);
  expect(buttonState(button())).toBe('ready');
  expect(alerts()).toEqual([expect.stringMatching(/^Lost the connection .* result is not known/)]);
});

it('a start that gets no answer while nothing runs has failed', async () => {
  const { api } = await render({ post: unanswered });
  await startOn(api, 'Settings');
  expect(alerts()).toEqual(['Update failed: Failed to fetch']);
});

it.each(Object.keys(PAGES))('%s, a start refused because an update runs follows that one', async (page) => {
  const started = nextRun();
  const run = stream(started);
  const server = { streams: [run] };
  // another tab started one after this page was opened
  server.post = () => { server.job = job(started, 'running', []); return busyRefusal(); };
  const { api } = await render(server);
  await startOn(api, page);
  await run.send(api, 'Applying grafana');
  expect(buttonState(button())).toBe('busy');
  expect(main()).toContain('Applying grafana');
  expect(main()).not.toContain('Busy:');
  await run.end(api, 'Update complete');
  expect(buttonState(button())).toBe('ready');
  expect(main()).toContain(page === 'Settings' ? 'Update complete.' : 'Image update complete.');
});

it('a start refused while no update runs keeps the refusal', async () => {
  const server = {};
  // a rollback holds the lock; the last update is over
  server.post = () => { server.job = job(nextRun(), 'success', ['Update complete']); return busyRefusal(); };
  const { api } = await render(server);
  await startOn(api, 'Settings');
  expect(document.querySelector('.stack-section .warning-banner').textContent).toBe(`Busy: ${BUSY}`);
  expect(main()).not.toContain('Update complete');
  expect(server.asked).not.toContain('GET /api/stack/update/job/stream');
});

it('does not take the output of another run for the one it followed', async () => {
  const started = nextRun();
  const other = nextRun();
  const first = stream(started);
  const next = stream(other);
  const { api, server } = await render({ streams: [first, next] });
  fakePollTimers();
  await startOn(api, 'Settings');
  await first.send(api, 'Applying grafana');
  server.job = job(started, 'running', []);
  await first.drop(api);
  // by the time it follows again, another run has taken its place
  await next.end(api, 'Update complete');
  server.job = job(other, 'success', ['Update complete']);
  await tick(api, 2500);
  expect(alerts()).toEqual([expect.stringContaining(NOT_KNOWN)]);
  expect(main()).not.toContain('Update complete');
  expect(log()).toContain('Applying grafana');
});

it('counts only tries in a row against a server it cannot reach', async () => {
  const started = nextRun();
  const first = stream(started);
  const again = stream(started);
  const { api, server } = await render({ streams: [first, again] });
  fakePollTimers();
  await startOn(api, 'Settings');
  server.down = true;
  await first.drop(api);
  await tick(api, 80 * 1000);
  server.job = job(started, 'running', []);
  server.down = false;
  await tick(api, 2500);
  await again.send(api, 'Applying n8n');
  server.down = true;
  await again.drop(api);
  await tick(api, 80 * 1000);
  expect(buttonState(button())).toBe('busy');
  server.job = job(started, 'success', ['Update complete']);
  server.down = false;
  await tick(api, 2500);
  expect(main()).toContain('Update complete.');
  expect(alerts()).toEqual([]);
});

it('keeps to its own run when the server still shows the one before', async () => {
  const run = stream(nextRun());
  const { api, server } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  await run.send(api, 'Applying grafana');
  server.job = job(nextRun(), 'success', ['Update complete']);
  await go(api, '/help');
  await show(api, 'Settings');
  expect(buttonState(button())).toBe('busy');
  expect(log()).toContain('Applying grafana');
  expect(main()).not.toContain('Update complete');
  await run.end(api, 'Update complete');
  expect(main()).toContain('Update complete.');
});

// What is left to do by hand stays listed after a reload, when its result does not
// come back, until it is dismissed or a later update replaces it.
const DONE = [MANUAL, 'Update complete'];
const listed = () => screen.queryAllByRole('listitem').filter((li) => li.textContent === PG);
const dismissButton = () => screen.queryByRole('button', { name: 'Dismiss the manual update list' });
// the job of a run whose result the page before the reload had
const seen = (log) => {
  const started = nextRun();
  window.sessionStorage.setItem(SHOWN_KEY, started);
  return job(started, 'success', log);
};

it.each(Object.keys(PAGES))('%s lists the manual updates after a reload, quietly', async (page) => {
  const { api } = await render({ job: seen(DONE) });
  await show(api, page);
  expect(listed()).toHaveLength(1);
  expect(alerts()).toEqual([]);
  expect(notices()).toEqual([]);
  expect(main()).not.toContain('pdate complete');
  expect(document.querySelector('.update-progress')).toBeNull();
  await go(api, '/help');
  await show(api, page);
  expect(listed()).toHaveLength(1);
});

it.each([
  ['Operations', () => screen.getByRole('heading', { level: 1 })],
  ['Settings', () => screen.getByRole('group', { name: 'Stack management' })],
])('on %s, the list can be dismissed, for good in this tab', async (page, home) => {
  const server = { job: seen(DONE) };
  const { api } = await render(server);
  await show(api, page);
  await click(api, dismissButton());
  expect(listed()).toEqual([]);
  expect(dismissButton()).toBeNull();
  expect(document.activeElement).toBe(home());
  expect(window.sessionStorage.getItem('stack_update_manual_dismissed')).toBe(server.job.started);
  for (const to of Object.keys(PAGES)) {
    await show(api, to);
    expect(listed()).toEqual([]);
  }
});

it('does not list what was dismissed before a reload, and does list a later run', async () => {
  const before = seen(DONE);
  window.sessionStorage.setItem('stack_update_manual_dismissed', before.started);
  const server = { job: before };
  const { api } = await render(server);
  await show(api, 'Settings');
  expect(listed()).toEqual([]);
  server.job = seen(DONE);
  await go(api, '/help');
  await show(api, 'Settings');
  expect(listed()).toHaveLength(1);
});

it('lists them after a reload also when they were said in notices', async () => {
  const run = stream(nextRun());
  const { api, server } = await render({ streams: [run] });
  await startOn(api, 'Settings');
  await go(api, '/help');
  server.job = job(run.response.headers.get('X-Job-Started'), 'success', DONE);
  await run.end(api, ...DONE);
  expect(notices()).toEqual([MANUAL]);
  await show(api, 'Settings');
  expect(listed()).toHaveLength(1);
  expect(alerts()).toEqual([]);
});

it('a later update replaces the list, with Dismiss once it has ended', async () => {
  const run = stream(nextRun());
  const { api } = await render({ job: seen(DONE), streams: [run] });
  await startOn(api, 'Settings');
  await run.send(api, 'Pulling images...', 'Manual update needed: qdrant: run Y');
  expect(listed()).toEqual([]);
  expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toContain('qdrant: run Y');
  expect(dismissButton()).toBeNull();
  await run.end(api, 'Update complete');
  expect(dismissButton()).not.toBeNull();
});

it('a later update with nothing to do by hand empties the list', async () => {
  const run = stream(nextRun());
  const { api } = await render({ job: seen(DONE), streams: [run] });
  await startOn(api, 'Settings');
  await run.end(api, 'Pulling images...', 'Update complete');
  expect(listed()).toEqual([]);
});

it('a refused update leaves the list', async () => {
  const { api } = await render({ job: seen(DONE), post: busyRefusal });
  await startOn(api, 'Settings');
  expect(main()).toContain(BUSY);
  expect(listed()).toHaveLength(1);
});

it.each([
  'ERROR: a profile switch is in progress; try again when it finishes',
  'ERROR: A secret rotation is in progress; try again when it finishes',
])('a refusal that comes as a stream leaves the list: %s', async (line) => {
  const run = stream(null);
  const { api } = await render({ job: seen(DONE), streams: [run] });
  await startOn(api, 'Settings');
  // the line, and only later the end of the stream
  await run.send(api, line);
  expect(listed()).toHaveLength(1);
  await run.end(api);
  expect(main()).toContain('Busy: ');
  expect(listed()).toHaveLength(1);
});

it('an answer about the job that comes after the run has ended here leaves its alert', async () => {
  const started = nextRun();
  const run = stream(started);
  let answerNow;
  const server = { streams: [run], held: new Promise((resolve) => { answerNow = resolve; }) };
  const { api } = await render(server);
  await startOn(api, 'Settings');
  await run.end(api, ...DONE);
  server.job = job(started, 'success', DONE);
  await act(async () => { answerNow(); });
  await settle(api);
  expect(alerts()).toEqual([expect.stringContaining(PG)]);
});

it.each(Object.keys(PAGES))('%s, given a result late that notices named, lists it without an alert', async (page) => {
  const run = stream(nextRun());
  const { api } = await render({ streams: [run] });
  await startOn(api, page);
  await go(api, '/help');
  await run.end(api, ...DONE);
  expect(notices()).toEqual([MANUAL]);
  // the mock server has no job: the list is that of the result the page was given
  await show(api, page);
  expect(listed()).toHaveLength(1);
  expect(alerts()).toEqual([]);
});
