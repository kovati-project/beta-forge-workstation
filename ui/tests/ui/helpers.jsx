// Shared test helpers: render the real <App/> against the mock API and wait for it
// to go quiet.
import { act, render } from '@testing-library/react';
import { vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { App } from '../../src/App';
import { createMockApi } from '../../tools/mock-api/index.js';
import { withFailureMark } from '../../src/utils/apiErrors.js';
import { pendingLiveRegions } from './liveRegions';

// What the app writes to console.error when a request of its own fails
// ("Failed to fetch alerts:", Error). That is the app reporting a failure it
// handled, not a defect: expected when the backend is down, a bug when it is up.
const APP_LOG = /^(Failed to |MCP test failed|Profile recommendation failed|Failed )/;
const isAppLog = (args) => typeof args[0] === 'string' && APP_LOG.test(args[0]) && args[1] instanceof Error;

export function captureConsole() {
  const errors = [];
  const warnings = [];
  vi.spyOn(console, 'error').mockImplementation((...args) => { errors.push(args); });
  vi.spyOn(console, 'warn').mockImplementation((...args) => { warnings.push(args); });
  const text = (args) => args.map((a) => (a instanceof Error ? `${a.name}: ${a.message}` : String(a))).join(' ').slice(0, 400);
  return {
    errors,
    warnings,
    // console.error calls that are not the app reporting a failed request.
    unexpected: () => errors.filter((a) => !isAppLog(a)).map(text),
    // Every console.error, including the app's own failure logs.
    all: () => errors.map(text),
  };
}

// Wait until no request is in flight and no new one has been made for a few
// ticks, no page is still loading its code (App.jsx loads pages lazily) and no
// live region is still waiting for its text (liveRegions.js). Such a region gets
// it LIVE_REGION_DELAY_MS after it is put on the page, with no request to show
// for it, so quiet ticks alone can end before it does. A test that holds requests
// open on purpose says how many in `held`: settle() waits for exactly that many
// in flight.
export async function settle(api, { ticks = 4, limitMs = 5000, held = 0 } = {}) {
  const deadline = Date.now() + limitMs;
  let last = -1;
  let stable = 0;
  let filled = 0; // ticks in a row with no live region waiting
  const pageLoading = () => document.querySelector('.page-loading') !== null;
  while (Date.now() < deadline) {
    await act(async () => { await new Promise((r) => setTimeout(r, 25)); });
    filled = pendingLiveRegions() === 0 ? filled + 1 : 0;
    if (api.inflight === held && api.calls.length === last && !pageLoading()) {
      stable += 1;
      // One tick to spare after the last region is filled.
      if (stable >= ticks && filled >= 2) return;
    } else {
      stable = 0;
      last = api.calls.length;
    }
  }
}

// Render the app at `route` (e.g. '/monitor/alerts') with the backend in `mode`.
// `mock` is more createMockApi options (activeProfile, role, disabledServices ...).
export async function renderPage(route, { mode = 'normal', overrides, mock = {}, api = createMockApi({ mode, overrides, ...mock }), wait = true } = {}) {
  // As utils/http.js does for the real fetch: its rejections are marked as no answer.
  window.fetch = withFailureMark((input, init) => api.fetch(input, init));
  globalThis.fetch = window.fetch;
  window.location.hash = `#${route}`;
  const con = captureConsole();
  const view = render(<AppProvider><App /></AppProvider>);
  if (wait) await settle(api);
  return { api, con, ...view };
}

export const pageText = (container) => container.textContent.replace(/\s+/g, ' ');

// Whether a button can be used: 'busy' while its own action runs (BusyButton:
// aria-disabled, so it keeps the focus), 'disabled' for any other reason.
export function buttonState(el) {
  if (el.disabled) return 'disabled';
  return el.getAttribute('aria-disabled') === 'true' ? 'busy' : 'ready';
}

// Fake the timers the pollers use (utils/poll.js chains setTimeout) so a test can
// jump to the next poll with vi.advanceTimersByTime; the fake clock also follows
// real time, so settle()'s short waits still end.
export function fakePollTimers() {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'],
    shouldAdvanceTime: true,
  });
}

// The mock API, with a switch that makes it hang. `headers`: not even a status
// line. `body`: a 200 whose body never ends. As with a real fetch, giving the
// signal up rejects the request, or the read of the body, with its reason.
export function hangingApi(opts) {
  const api = createMockApi(opts);
  const answer = api.fetch;
  const held = [];          // { path, signal } of every request left unanswered
  let matches = () => false;
  let kind = 'headers';
  api.fetch = (input, init = {}) => {
    const { pathname } = new URL(String(input), 'http://localhost');
    if (!matches(pathname)) return answer(input, init);
    const { signal } = init;
    held.push({ path: pathname, signal });
    const givenUp = (reject) => signal?.addEventListener('abort', () => reject(signal.reason));
    if (kind === 'body') {
      const body = new ReadableStream({ start(c) { givenUp((reason) => c.error(reason)); } });
      return Promise.resolve(new Response(body, { status: 200 }));
    }
    return new Promise((_, reject) => givenUp(reject));
  };
  return {
    api,
    held,
    hang(what = () => true, as = 'headers') {
      matches = typeof what === 'function' ? what : (path) => what.includes(path);
      kind = as;
    },
    recover() { matches = () => false; },
    // Requests to `path` still waiting.
    open: (path) => held.filter((h) => h.path === path && !h.signal?.aborted).length,
  };
}
