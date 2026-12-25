// Shared test helpers: render the real <App/> against the mock API and wait for it
// to go quiet.
import { act, render } from '@testing-library/react';
import { vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { App } from '../../src/App';
import { LIVE_REGION_DELAY_MS } from '../../src/hooks/useLiveRegionReady';
import { createMockApi } from '../../tools/mock-api/index.js';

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

// Quiet ticks that outlast a live region's delay (hooks/useLiveRegionReady.js).
// Such a region gets its text that long after it is put on the page, which with
// no request to show for it can be in the first quiet tick; so one tick for that
// and one to spare. Each tick's timer is set after the region's, so it cannot
// overtake it however busy the machine is.
const TICK_MS = 25;
const QUIET_TICKS = Math.ceil(LIVE_REGION_DELAY_MS / TICK_MS) + 2;

// Wait until no request is in flight and no new one has been made for a few
// ticks, and no page is still loading its code (App.jsx loads pages lazily).
export async function settle(api, { ticks = QUIET_TICKS, limitMs = 5000 } = {}) {
  const deadline = Date.now() + limitMs;
  let last = -1;
  let stable = 0;
  const pageLoading = () => document.querySelector('.page-loading') !== null;
  while (Date.now() < deadline) {
    await act(async () => { await new Promise((r) => setTimeout(r, TICK_MS)); });
    if (api.inflight === 0 && api.calls.length === last && !pageLoading()) {
      stable += 1;
      if (stable >= ticks) return;
    } else {
      stable = 0;
      last = api.calls.length;
    }
  }
}

// Render the app at `route` (e.g. '/monitor/alerts') with the backend in `mode`.
export async function renderPage(route, { mode = 'normal', overrides, api = createMockApi({ mode, overrides }), wait = true } = {}) {
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  window.location.hash = `#${route}`;
  const con = captureConsole();
  const view = render(<AppProvider><App /></AppProvider>);
  if (wait) await settle(api);
  return { api, con, ...view };
}

export const pageText = (container) => container.textContent.replace(/\s+/g, ' ');

// Fake the timers the pollers use (utils/poll.js chains setTimeout) so a test can
// jump to the next poll with vi.advanceTimersByTime; the fake clock also follows
// real time, so settle()'s short waits still end.
export function fakePollTimers() {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'],
    shouldAdvanceTime: true,
  });
}
