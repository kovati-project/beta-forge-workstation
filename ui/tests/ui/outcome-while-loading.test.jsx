// A restart (Operations) or a rollback (Settings > Stack) that ends while its page
// only says it is loading is shown once the page can show it, not dropped.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { error } from '../../tools/mock-api/index.js';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const go = async (api, path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api);
};
const count = (text) => document.body.textContent.split(text).length - 1;
const main = () => document.getElementById('main-content').textContent;
const alertsInPage = () => [...document.querySelectorAll('#main-content [role="alert"]')];

const restartButton = () => [...document.querySelectorAll('.btn-restart')].find((b) => !b.disabled);
const ACTIONS = {
  'an Operations restart': {
    path: '/operations',
    load: '/api/operations/runbook', // the page shows only "Loading" until it has this
    post: '/api/operations/restart-service',
    failure: { 'POST /api/operations/restart-service': () => error(500, 'boom') },
    said: { failure: 'boom', success: 'restarted (running)' },
    open: (api) => click(api, screen.getByRole('tab', { name: /^Services/ })),
    button: restartButton,
    confirm: 'Restart',
  },
  'a Stack rollback': {
    path: '/settings',
    load: '/api/stack/images',
    post: '/api/stack/rollback/prometheus',
    failure: { 'POST /api/stack/rollback/prometheus': () => error(500, 'boom') },
    // its own image and digest, which the test looks for
    success: { 'POST /api/stack/rollback/prometheus': () => ({
      service: 'prometheus', image: 'prom/prometheus:v3.14.0', image_id: 'sha256:cccccccccccc3333', verified: true,
    }) },
    said: { failure: 'Rollback failed:', success: 'prometheus rolled back to' },
    open: async () => {},
    button: () => screen.getByRole('button', { name: 'Roll back prometheus' }),
    confirm: 'Roll back',
  },
};
const CASES = Object.keys(ACTIONS).flatMap((name) => [[name, 'failure'], [name, 'success']]);

// Starts the action and leaves its page; the answer is held until `end()`.
async function start(name, result) {
  const action = ACTIONS[name];
  const view = await renderPage('/help', { overrides: action[result] });
  const { api } = view;
  const { fetch } = window;
  const holds = new Map();
  const asked = [];
  window.fetch = globalThis.fetch = function send(url, init) {
    if (holds.has(String(url))) return holds.get(String(url)).then(() => send(url, init));
    asked.push(String(url));
    return fetch(url, init);
  };
  // Holds the requests to `url` until the returned function is called.
  const hold = (url) => {
    let release;
    holds.set(url, new Promise((resolve) => { release = resolve; }));
    return async () => {
      holds.delete(url);
      await act(async () => { release(); });
      await settle(api);
    };
  };
  const show = async () => {
    await go(api, action.path);
    await action.open(api);
  };
  const end = hold(action.post);
  await show();
  await click(api, action.button());
  await answer(api, action.confirm);
  expect(buttonState(action.button())).toBe('busy');
  await go(api, '/help');
  return { action, api, asked, hold, show, end };
}

const at = (hour, minute) => new Date(2026, 0, 1, hour, minute);
const finishedAt = (date) => `(finished at ${date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })})`;

// Once, in the page and nowhere else; a failure is an alert.
function expectShownOnce(action, result) {
  const text = action.said[result];
  expect(count(text)).toBe(1);
  expect(main()).toContain(text);
  expect(alertsInPage().filter((a) => a.textContent.includes(text))).toHaveLength(result === 'failure' ? 1 : 0);
  expect(notices()).toEqual([]);
}

// ... and it is gone at the next visit.
async function expectGoneAfterwards(api, show, action, result) {
  await go(api, '/help');
  await show();
  expect(count(action.said[result])).toBe(0);
  expect(notices()).toEqual([]);
}

it.each(CASES)('%s: a %s while the page loads is shown once it has loaded', async (name, result) => {
  const { action, api, asked, hold, show, end } = await start(name, result);
  const loaded = hold(action.load);
  await go(api, action.path);
  expect(main()).toMatch(/Loading (operations data|stack images)/);
  vi.setSystemTime(at(9, 5));
  await end();
  vi.setSystemTime(at(11, 30));
  const before = asked.length;
  await loaded();
  await action.open(api);
  expectShownOnce(action, result);
  expect(main()).toContain(finishedAt(at(9, 5)));
  expect(buttonState(action.button())).toBe('ready');
  // the image list asked for during the rollback may be older than its end
  if (name === 'a Stack rollback' && result === 'success') {
    expect(asked.slice(before).filter((url) => url === action.load)).toHaveLength(2);
  }
  await expectGoneAfterwards(api, show, action, result);
});

it.each(CASES)('%s: a %s while the page loads is kept when it is left before it loaded', async (name, result) => {
  const { action, api, hold, show, end } = await start(name, result);
  const loaded = hold(action.load);
  await go(api, action.path);
  vi.setSystemTime(at(9, 5));
  await end();
  await go(api, '/help');
  await loaded();
  expect(count(action.said[result])).toBe(0);
  expect(notices()).toEqual([]);

  vi.setSystemTime(at(11, 30));
  await show();
  expectShownOnce(action, result);
  expect(main()).toContain(finishedAt(at(9, 5)));
  expect(buttonState(action.button())).toBe('ready');
  await expectGoneAfterwards(api, show, action, result);
});

it.each(CASES)('%s: a %s after the page has loaded is shown at once', async (name, result) => {
  const { action, api, show, end } = await start(name, result);
  await show();
  expect(buttonState(action.button())).toBe('busy');
  await end();
  expectShownOnce(action, result);
  expect(main()).not.toContain('finished at');
  expect(buttonState(action.button())).toBe('ready');
  await expectGoneAfterwards(api, show, action, result);
});
