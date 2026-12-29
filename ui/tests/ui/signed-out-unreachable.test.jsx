// A background read that fails says what happened: "unreachable" only when there
// was no answer, the server's reason for an answer with an error, and that the
// user may be signed out when the sign-in has expired (the API's 401, or Caddy's
// forward_auth redirecting to Authentik). Sidebar, Dashboard metrics and activity,
// Monitor hotspots and tiles, and the active alerts.
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import { error, reply, signInRedirect } from '../../tools/mock-api/index.js';
import { appReducer, initialState } from '../../src/context/appReducer';
import {
  SIGNED_OUT, failureLine, failureText, isSignedOut, readFailure, retryNote,
} from '../../src/utils/apiErrors.js';

const offline = () => { throw new TypeError('Failed to fetch'); };
const SIGNED_OUT_RE = /You may be signed out\. Reload the page to sign in\./;

// [what, reply, expected for an endpoint whose words for no answer are `unreachable`]
const cases = (unreachable, answered) => [
  ['a network error', offline, unreachable],
  ['an empty 502 from Caddy', () => reply(502), unreachable],
  ['HTTP 500 with detail.message', () => error(500, 'boom'), new RegExp(`${answered}boom`)],
  ['HTTP 500 without a body', () => reply(500), new RegExp(`${answered}HTTP 500`)],
  ['HTTP 403 (signed in, no role)', () => error(403, 'Admin only: not for you'), new RegExp(`${answered}Admin only: not for you`)],
  ['HTTP 401', () => error(401, 'Authentication required'), SIGNED_OUT_RE],
  // The mock rejects it like a browser unless the request says redirect: 'manual'.
  ['the redirect to the sign-in page', signInRedirect, SIGNED_OUT_RE],
];
const without = (text, re) => (re === SIGNED_OUT_RE ? expect(text).not.toMatch(/unreachable|retrying/) : null);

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

  it('a 401 keeps the server\'s reason for whoever wants it', async () => {
    expect(await readFailure(json(401, { detail: { message: 'Authentication required' } })))
      .toEqual({ kind: 'signed-out', reason: 'Authentication required', status: 401 });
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
