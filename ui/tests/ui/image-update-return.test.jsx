// An image update belongs to neither Operations nor Settings > Stack: it shows as
// running on both, also after leaving, and its end is said once.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { error } from '../../tools/mock-api/index.js';
import { SERVICE_ACTION_TIMEOUT_MS } from '../../src/utils/serviceActions.js';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const PG = 'postgres holds a database, so it was not recreated: run X';
const MANUAL = `Manual update needed: ${PG}`;

// A stream that says what and when the test wants.
function stream() {
  let controller;
  const body = new ReadableStream({ start: (c) => { controller = c; } });
  const send = async (api, ...lines) => {
    await act(async () => {
      lines.forEach((line) => controller.enqueue(new TextEncoder().encode(`data: ${line}\n\n`)));
    });
    await settle(api);
  };
  const end = async (api, ...lines) => {
    await send(api, ...lines);
    await act(async () => { controller.close(); });
    await settle(api);
  };
  return { response: new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }), send, end };
}

const go = async (api, path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api);
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const PAGES = { Operations: '/operations', Settings: '/settings' };
// Go to a page's Update Images button.
const show = async (api, page) => {
  await go(api, PAGES[page]);
  if (page === 'Operations') await click(api, screen.getByRole('tab', { name: 'Maintenance' }));
};
const button = () => screen.getByRole('button', { name: /Update Images|Updating/ });
const main = () => document.getElementById('main-content').textContent;
const count = (text) => document.body.textContent.split(text).length - 1;
// The mock API answers whole bodies only: the update's stream is put in its place.
async function render(route) {
  const run = stream();
  const view = await renderPage(route);
  run.sent = 0;
  const { fetch } = window;
  window.fetch = globalThis.fetch = (url, init) => {
    if (String(url) !== '/api/stack/update') return fetch(url, init);
    run.sent += 1;
    return Promise.resolve(run.response);
  };
  return { ...view, run };
}

async function start(page) {
  const { api, run } = await render('/help');
  await show(api, page);
  await click(api, button());
  await answer(api, 'Update Images');
  return { api, run };
}

it.each([
  ['Operations', 'Operations'], ['Settings', 'Settings'],
  ['Operations', 'Settings'], ['Settings', 'Operations'],
])('started on %s, it runs on %s after leaving, and ends there once', async (from, to) => {
  const { api, run } = await start(from);
  await run.send(api, 'Pulling images from compose.yml...', MANUAL);
  await go(api, '/help');
  await show(api, to);

  expect(buttonState(button())).toBe('busy');
  await click(api, button());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(count(PG)).toBeGreaterThan(0);
  await run.send(api, 'Applying grafana');
  expect(main()).toContain('Applying grafana');

  await run.end(api, 'Update complete');
  expect(buttonState(button())).toBe('ready');
  expect(main()).toContain(to === 'Settings' ? 'Update complete.' : 'Image update complete.');
  expect(main()).not.toContain('finished at');
  expect(screen.getAllByRole('listitem').filter((li) => li.textContent === PG)).toHaveLength(1);
  expect(notices()).toEqual([]);
  expect(run.sent).toBe(1);
});

it.each(Object.keys(PAGES))('on %s, a success while away is shown once on return', async (page) => {
  const { api, run } = await start(page);
  await go(api, '/help');
  await run.end(api, 'Update complete');
  expect(notices()).toEqual([]);

  await show(api, page);
  expect(buttonState(button())).toBe('ready');
  expect(main()).toMatch(/pdate complete \(finished at .+\)\./);
  await go(api, '/help');
  await show(api, page);
  expect(main()).not.toContain('pdate complete');
});

it.each([
  ['Operations', 'Image update failed: Update finished with 1 error(s): x'],
  ['Settings', 'Update finished with 1 error(s): x'],
])('on %s, a failure while away is one notice and no second report', async (page, notice) => {
  const { api, run } = await start(page);
  // looked at and left again while it still runs
  await go(api, '/help');
  await show(api, page);
  expect(buttonState(button())).toBe('busy');
  await go(api, '/help');
  await run.end(api, MANUAL, 'Update finished with 1 error(s): x');
  const said = [notice, MANUAL];
  expect(notices()).toEqual(said);

  for (const to of Object.keys(PAGES)) {
    await show(api, to);
    expect(buttonState(button())).toBe('ready');
    expect(notices()).toEqual(said);
    expect(document.querySelector('#main-content [role="alert"]')).toBeNull();
  }
});

it.each([
  ['Operations', 'Settings'], ['Settings', 'Operations'],
])('started on %s, a failure seen on %s is said there alone', async (from, to) => {
  const { api, run } = await start(from);
  await show(api, to);
  await run.end(api, 'ERROR: boom', 'Update finished with 1 error(s): x');
  expect(screen.getByRole('alert').textContent).toBe('Update finished with 1 error(s): x');
  expect(notices()).toEqual([]);
});

it.each(Object.keys(PAGES))('on %s, a busy refusal while away is one notice', async (page) => {
  let refuse;
  const reply = new Promise((resolve) => { refuse = resolve; });
  const { api } = await renderPage('/help', { overrides: { 'POST /api/stack/update': () => reply } });
  await show(api, page);
  await act(async () => { fireEvent.click(button()); });
  await settle(api);
  await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: 'Update Images' }).at(-1)); });
  await settle(api, { held: 1 });
  const goHeld = async (path) => {
    await act(async () => { window.location.hash = `#${path}`; });
    await settle(api, { held: 1 });
  };
  await goHeld('/help');
  await goHeld(PAGES[page]);
  if (page === 'Operations') {
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: 'Maintenance' })); });
  }
  expect(buttonState(button())).toBe('busy');
  await goHeld('/help');
  await act(async () => { refuse(error(409, 'a stack update or rollback is already running', { code: 'busy' })); });
  await settle(api);

  const notice = ['Images were not updated. Busy: a stack update or rollback is already running'];
  expect(notices()).toEqual(notice);
  await show(api, page);
  expect(buttonState(button())).toBe('ready');
  expect(count('a stack update or rollback is already running')).toBe(1);
});

it('is still running after a silence longer than the idle timeout', async () => {
  const { api, run } = await render('/settings');
  fakePollTimers();
  await click(api, button());
  await answer(api, 'Update Images');
  await act(async () => { await vi.advanceTimersByTimeAsync(2 * SERVICE_ACTION_TIMEOUT_MS); });
  expect(buttonState(button())).toBe('busy');
  await run.end(api, 'Update complete');
  expect(main()).toContain('Update complete.');
});
