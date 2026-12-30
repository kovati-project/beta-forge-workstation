// A background read that fails says what happened: "unreachable" only when there
// was no answer, the server's reason for an answer with an error, that the user
// may be signed out when the sign-in has expired (Caddy's forward_auth redirecting
// to Authentik), that the API refused the request as not signed in for the API's
// own 401 (the UI opened on :8800, where reloading leads to no sign-in), and that
// the answer was not JSON for a 200 that cannot be read. Sidebar, Dashboard
// metrics, activity and services notice, Monitor hotspots, tiles and history
// graphs, the active alerts and the alert history.
import { act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { error, reply, signInRedirect } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { appReducer, initialState } from '../../src/context/appReducer';
import {
  NOT_JSON, NOT_SIGNED_IN, SIGNED_OUT, failureLine, failureText, isSignedOut, needsSignIn, readFailure,
  retryNote,
} from '../../src/utils/apiErrors.js';

const offline = () => { throw new TypeError('Failed to fetch'); };
const SIGNED_OUT_RE = /You may be signed out\. Reload the page to sign in\./;
const NOT_SIGNED_IN_RE = /The API refused the request as not signed in: Authentication required: send an API key/;
const NOT_JSON_RE = /The API answered with something that isn't JSON/;
// The API's own 401 (api/access.py unauthorized()), as on :8800 with sign-in on.
const API_401 = 'Authentication required: send an API key (Authorization: Bearer nk_... or X-API-Key) '
  + 'or sign in through https://ai.local/loadout/';
// A 200 whose body is a page, not JSON, without a redirect.
const htmlPage = () => ({ __reply: true, status: 200, contentType: 'text/html; charset=utf-8', text: '<!doctype html><title>Hi</title>' });

// [what, reply, expected for an endpoint whose words for no answer are `unreachable`]
const cases = (unreachable, answered) => [
  ['a network error', offline, unreachable],
  ['an empty 502 from Caddy', () => reply(502), unreachable],
  ['HTTP 500 with detail.message', () => error(500, 'boom'), new RegExp(`${answered}boom`)],
  ['HTTP 500 without a body', () => reply(500), new RegExp(`${answered}HTTP 500`)],
  ['HTTP 403 (signed in, no role)', () => error(403, 'Admin only: not for you'), new RegExp(`${answered}Admin only: not for you`)],
  ['the API\'s own 401', () => error(401, API_401), NOT_SIGNED_IN_RE],
  ['a 401 that is not the API\'s (no error body)', () => reply(401), SIGNED_OUT_RE],
  // The mock rejects it like a browser unless the request says redirect: 'manual'.
  ['the redirect to the sign-in page', signInRedirect, SIGNED_OUT_RE],
  ['a 200 that is not JSON', htmlPage, NOT_JSON_RE],
];
const SIGN_IN = [SIGNED_OUT_RE, NOT_SIGNED_IN_RE];
const without = (text, re) => {
  if (SIGN_IN.includes(re)) expect(text).not.toMatch(/unreachable|retrying/i);
  if (re === NOT_JSON_RE) expect(text).not.toMatch(/unreachable|Could not reach/i);
};

describe('Sidebar: the /status poll failing', () => {
  it.each(cases(/Backend unreachable/, 'Backend error: '))('%s', async (_, fail, shown) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': fail } });
    const footer = container.querySelector('.sidebar-footer');
    expect(pageText(footer)).toMatch(shown);
    expect(footer.querySelector('.dot-red')).not.toBeNull();
    without(pageText(footer), shown);
    // the same words for the live region outside the drawer
    expect(container.querySelector('.sidebar + .live-empty').textContent).toMatch(shown);
  });

  it('keeps the request\'s own error in the title', async () => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': offline } });
    const item = container.querySelector('.sidebar-footer-item');
    expect(item.getAttribute('title')).toBe('Backend unreachable (Failed to fetch)');
  });
});

describe('Dashboard: system metrics and activity', () => {
  it.each(cases(/API unreachable — retrying…/, 'API error: '))('system metrics: %s', async (_, fail, shown) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /api/metrics/system': fail } });
    const box = pageText(container.querySelector('.system-metrics'));
    expect(box).toMatch(shown);
    without(box, shown);
  });

  it.each(cases(/API unreachable — retrying…/, 'API error: '))('activity: %s', async (_, fail, shown) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /api/activity': fail } });
    const feed = pageText(container.querySelector('.activity-feed'));
    expect(feed).toMatch(shown);
    without(feed, shown);
  });
});

describe('Monitor overview: Hotspots and the tiles', () => {
  it.each(cases(/Could not reach \/api\/metrics\/gpu/, ''))('GPU telemetry: %s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor', { overrides: { 'GET /api/metrics/gpu': fail } });
    expect(pageText(container.querySelector('.hs'))).toMatch(shown);
    expect(pageText(container.querySelector('.mt-tiles'))).toMatch(shown);
  });

  it.each(cases(/API unreachable/, 'API error: '))('host metrics: %s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor', { overrides: { 'GET /api/metrics/system': fail } });
    expect(pageText(container.querySelector('.hs'))).toMatch(shown);
    expect(pageText(container.querySelector('.mt-tiles'))).toMatch(shown);
  });

  // the Containers tile, the container section under the tiles, and "Top containers"
  it.each(cases(/Could not reach \/api\/metrics\/containers/, ''))('container metrics: %s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor', { overrides: { 'GET /api/metrics/containers': fail } });
    expect(pageText(container.querySelector('.hs'))).toMatch(new RegExp(`Unavailable: container metrics.*${shown.source}`));
    const tiles = pageText(container.querySelector('.mt'));
    expect(tiles).toMatch(new RegExp(`Containers ?unavailable ?[^·]*${shown.source}`));
    expect(tiles).toMatch(new RegExp(`Unavailable: container metrics ?[^·]*${shown.source}`));
  });

  it('a GPU answer that lists no GPU is not called unreachable', async () => {
    const { container } = await renderPage('/monitor', { overrides: { 'GET /api/metrics/gpu': () => ({}) } });
    expect(pageText(container.querySelector('.hs'))).toMatch(/\/api\/metrics\/gpu reported no GPU/);
    expect(pageText(container.querySelector('.mt-tiles'))).not.toMatch(/Could not reach/);
  });
});

describe('Monitor overview: the Alerts tile', () => {
  it.each(cases(/Could not reach \/api\/alerts/, ''))('%s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor', { overrides: { 'GET /api/alerts': fail } });
    expect(pageText(container.querySelector('.mt-tiles'))).toMatch(new RegExp(`Alerts ?unknown ?${shown.source}`));
  });
});

describe('Monitor > Alerts: the active alerts', () => {
  it.each(cases(/Could not reach \/api\/alerts/, ''))('%s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor/alerts', { overrides: { 'GET /api/alerts': fail } });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: active alerts/);
    expect(text).toMatch(shown);
    expect(text).not.toMatch(/Alertmanager or the API is unreachable/);
  });
});

describe('Monitor overview: the history graphs', () => {
  const unreachable = /Could not reach the Loadout Manager API/;
  const each = ['/api/metrics/gpu/history', '/api/metrics/system/history']
    .flatMap((path) => cases(unreachable, '').map(([what, fail, shown]) => [path, what, fail, shown]));
  it.each(each)('%s: %s', async (path, _, fail, shown) => {
    const { container } = await renderPage('/monitor', { overrides: { [`GET ${path}`]: fail } });
    const history = pageText(container.querySelector('.rh'));
    expect(history).toMatch(shown);
    without(history, shown);
  });
});

describe('Monitor > Alerts: the alert history', () => {
  it.each(cases(/Could not reach the Loadout Manager API/, ''))('%s', async (_, fail, shown) => {
    const { container } = await renderPage('/monitor/alerts', { overrides: { 'GET /api/alerts/history': fail } });
    const text = pageText(container);
    expect(text).toMatch(new RegExp(`Unavailable: alert history ?[^.]*${shown.source}`));
    without(text.replace(/[^]*Unavailable: alert history/, ''), shown);
  });
});

describe('Dashboard: the services notice', () => {
  it.each(cases(/Could not reach \/api\/services/, ''))('%s', async (_, fail, shown) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /api/services': fail } });
    const grid = pageText(container.querySelector('.service-health-grid'));
    expect(grid).toMatch(new RegExp(`Unavailable: services ?[^.]*${shown.source}`));
    if (SIGN_IN.includes(shown)) expect(grid).not.toMatch(/Retrying/);
    else expect(grid).toMatch(/Retrying every 10 seconds/);
  });
});

// A failure text from the helper is a full sentence: a notice that adds its own
// sentence after it does not add a second period ("sign in.. Showing").
describe('notices about a list that is now old', () => {
  afterEach(() => vi.useRealTimers());
  const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  // /api/services answers, then `fail` on the next polls.
  const staleServices = async (route, fail) => {
    fakePollTimers();
    const state = { failing: false };
    const { container, api } = await renderPage(route, {
      overrides: { 'GET /api/services': () => (state.failing ? fail() : d.services()) },
    });
    state.failing = true;
    await advance(10000);
    await settle(api);
    return pageText(container);
  };

  it.each([
    ['the sign-in redirect', signInRedirect, SIGNED_OUT],
    ['the API\'s own 401', () => error(401, API_401), `${NOT_SIGNED_IN}: ${API_401}.`],
    ['a 200 that is not JSON', htmlPage, `${NOT_JSON}.`],
  ])('Expose, MCP servers and endpoints: %s', async (_, fail, sentence) => {
    const text = await staleServices('/expose', fail);
    const notice = `${sentence} Showing the last list received.`;
    expect(text).toContain(`Unavailable: MCP server status${notice}`);
    expect(text).toContain(`Unavailable: endpoint status${notice}`);
    expect(text).not.toMatch(/[^.]\.\. /);
  });

  it('Dashboard services notice: signed out, with the last list, does not say retrying', async () => {
    const text = await staleServices('/dashboard', signInRedirect);
    expect(text).toContain(`Unavailable: services${SIGNED_OUT} Showing the last list received.`);
    expect(text).not.toMatch(/[^.]\.\. |Retrying/);
  });

  it('Dashboard services notice: an error with the last list is retried', async () => {
    const text = await staleServices('/dashboard', () => error(500, 'Docker went away.'));
    expect(text).toContain('Unavailable: servicesDocker went away. Showing the last list received; retrying every 10 seconds.');
  });

  it('the /status notices: a reason that ends a sentence gets no second period', async () => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': () => error(500, 'The backend broke.') } });
    const text = pageText(container);
    expect(text).toContain('The backend broke. Retrying.');
    expect(text).not.toMatch(/[^.]\.\. /);
  });
});

// The browser's side, which the mock cannot build as a Response.
describe('utils/apiErrors: the failure of a read', () => {
  const json = (status, body, extra = {}) => Object.assign(
    new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
    extra,
  );
  const fake = (fields) => ({ ok: false, status: 0, type: 'basic', redirected: false, headers: new Headers(), json: async () => { throw new SyntaxError('no body'); }, ...fields });

  it('an opaque redirect (redirect: manual) is the sign-in', async () => {
    const response = fake({ type: 'opaqueredirect' });
    expect(isSignedOut(response)).toBe(true);
    expect(await readFailure(response)).toEqual({ kind: 'signed-out', reason: null, status: 0 });
  });

  it('a followed redirect to an HTML page is the sign-in; to JSON it is the answer', async () => {
    const html = fake({ ok: true, status: 200, redirected: true, headers: new Headers({ 'Content-Type': 'text/html; charset=utf-8' }) });
    expect(isSignedOut(html)).toBe(true);
    expect(await failureText(html, 'gone')).toBe(SIGNED_OUT);
    const data = fake({ ok: true, status: 200, redirected: true, headers: new Headers({ 'Content-Type': 'application/json' }) });
    expect(isSignedOut(data)).toBe(false);
  });

  it('the API\'s own 401 is "not signed in" with its reason: there is no sign-in to reload into', async () => {
    const failure = await readFailure(json(401, { detail: { message: 'Authentication required' } }));
    expect(failure).toEqual({ kind: 'not-signed-in', reason: 'Authentication required', status: 401 });
    expect(failureLine(failure, 'gone')).toBe(`${NOT_SIGNED_IN}: Authentication required`);
    expect(failureLine(failure, 'gone')).not.toMatch(/Reload/);
  });

  it('a 401 without the API\'s body is the sign-in\'s', async () => {
    expect(await readFailure(json(401))).toEqual({ kind: 'signed-out', reason: null, status: 401 });
    expect(await failureText(fake({ status: 401 }), 'gone')).toBe(SIGNED_OUT);
  });

  it('a 200 that is not JSON: after a followed redirect the sign-in, without one an unreadable answer', async () => {
    const page = () => new Response('<!doctype html><p>Sign in</p>', { status: 200, headers: { 'Content-Type': 'text/html' } });
    // followed to the sign-in page: the caller sees isSignedOut before reading the body
    const followed = Object.defineProperty(page(), 'redirected', { value: true });
    expect(isSignedOut(followed)).toBe(true);
    expect(await failureText(followed, 'gone')).toBe(SIGNED_OUT);
    // no redirect: the caller reads the body, which throws
    const direct = page();
    expect(isSignedOut(direct)).toBe(false);
    const thrown = await direct.json().catch((e) => e);
    expect(await readFailure(thrown)).toEqual({ kind: 'unreadable', reason: null, status: null });
    expect(await failureText(thrown, 'gone')).toBe(NOT_JSON);
    expect(NOT_JSON).not.toMatch(/unreachable/i);
  });

  it('a gateway error is no answer only without the API\'s body', async () => {
    expect(await failureText(json(504), 'gone', 'API error: ')).toBe('gone');
    expect(await failureText(json(502, { detail: { message: 'Authentik said no' } }), 'gone', 'API error: '))
      .toBe('API error: Authentik said no');
  });

  it('what fetch threw is no answer', async () => {
    const timeout = Object.assign(new Error('no answer within 15 seconds'), { name: 'TimeoutError' });
    expect(await failureText(timeout, 'gone')).toBe('gone');
    expect(await failureText(new TypeError('Failed to fetch'), 'gone')).toBe('gone');
  });

  it('failureLine and retryNote', () => {
    expect(failureLine({ kind: 'answered', reason: null, status: 418 }, 'gone', 'x: ')).toBe('x: HTTP 418');
    expect(retryNote('API unreachable')).toBe('⚠ API unreachable — retrying…');
    expect(retryNote(SIGNED_OUT)).toBe(`⚠ ${SIGNED_OUT}`);
    const refused = `${NOT_SIGNED_IN}: Authentication required`;
    expect(retryNote(refused)).toBe(`⚠ ${refused}`);
    expect(retryNote(NOT_JSON)).toBe(`⚠ ${NOT_JSON} — retrying…`);
    expect([SIGNED_OUT, refused, NOT_JSON, 'API unreachable', null].map(needsSignIn)).toEqual([true, true, false, false, false]);
  });
});

describe('appReducer: what the sidebar shows for a failed /status', () => {
  const failed = (state, message, shown) => appReducer(state, { type: 'SET_STATUS_ERROR', payload: message, shown });

  it('is cleared by the next good poll', () => {
    const down = failed(initialState, 'Failed to fetch', 'Backend unreachable');
    expect(down.statusShown).toBe('Backend unreachable');
    const back = appReducer(down, { type: 'SET_GPU_STATUS', payload: { switching: false }, now: 0 });
    expect(back.statusError).toBeNull();
    expect(back.statusShown).toBeNull();
  });

  it('changes when only the words change, for the same error', () => {
    const answered = failed(initialState, 'Authentication required', 'Backend error: Authentication required');
    const signedOut = failed(answered, 'Authentication required', SIGNED_OUT);
    expect(signedOut).not.toBe(answered);
    expect(signedOut.statusShown).toBe(SIGNED_OUT);
    expect(failed(signedOut, 'Authentication required', SIGNED_OUT)).toBe(signedOut);
  });
});
