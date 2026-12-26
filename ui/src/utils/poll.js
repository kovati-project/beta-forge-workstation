// One polling loop for the app's pollers (#287).
//
// - The next request is scheduled only after the previous one has finished
//   (setTimeout chain, not setInterval), so a slow endpoint never has two
//   requests in flight and a late answer cannot land after a newer one.
// - While the tab is hidden (document.visibilityState === 'hidden') nothing is
//   scheduled; when it becomes visible again it polls at once.
// - `poke()` polls now (e.g. after a write, or when the interval should
//   shorten); if a request is in flight it polls again as soon as it ends.
//   It resolves once a poll that started after it has ended, so a caller can
//   wait for an answer newer than its write.
// - After `stop()` the loop schedules nothing, and `tick` can ask `active()`
//   before it applies an answer, so a response that arrives after unmount (or
//   after the poller was replaced) is dropped.
// - `tick` gets a `signal` and must hand it to its fetch: a request the backend
//   never answers would otherwise end the loop, with old values left on screen.
//   After `timeoutMs` the signal aborts, and the fetch (or the read of its body)
//   rejects with an Error that says so: a failed poll like any other. Each
//   timeout in a row doubles the time allowed, up to MAX_STRETCH times, so a
//   slow endpoint gets through and a struggling one is asked less often.
//   `stop()` aborts it too (an AbortError, with `active()` false). Not for
//   actions (start, stop, switch, ...): those can take minutes.
// - A `tick` that sends no request this time returns SKIPPED: that says nothing
//   about how fast the backend is, so the time allowed stays as it is.
//
// `intervalMs` is a number or a function returning one (read before each wait).
export const POLL_TIMEOUT_MS = 15000;
// For routes that have to ask Docker or Prometheus before they can answer.
export const SLOW_POLL_TIMEOUT_MS = 30000;
const MAX_STRETCH = 4;
export const SKIPPED = Symbol('skipped');
// A timeout timer this late was not running (see startDeadline).
const LATE_MS = 5000;

// Aborts `request` (an AbortController) after `ms`; returns the function that calls
// that off. startPoll does this for its ticks; use it for a request of the same
// data made outside a loop. A timer that fires much later than asked was not
// running: the computer slept, or the browser held back a background tab. The
// answer has had no fair chance then, so the request gets `ms` once more.
export function startDeadline(request, ms) {
  let since = Date.now();
  let again = true;
  let timer;
  const expire = () => {
    if (again && Date.now() - since > ms + LATE_MS) {
      again = false;
      since = Date.now();
      timer = setTimeout(expire, ms);
      return;
    }
    const reason = new Error(`no answer within ${Math.round(ms / 1000)} seconds`);
    reason.name = 'TimeoutError';
    request.abort(reason);
  };
  timer = setTimeout(expire, ms);
  return () => clearTimeout(timer);
}

export function startPoll(tick, intervalMs, { doc = globalThis.document, timeoutMs = POLL_TIMEOUT_MS } = {}) {
  let stopped = false;
  let running = false;
  let again = false;
  let timer = null;
  let waiting = []; // poke()s not yet served by a poll that started after them
  let inFlight = null; // AbortController of the poll that is running
  let allowed = timeoutMs;

  const hidden = () => doc?.visibilityState === 'hidden';
  const active = () => !stopped;
  const delay = () => (typeof intervalMs === 'function' ? intervalMs() : intervalMs);

  const clear = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };

  const schedule = () => {
    clear();
    if (stopped || hidden()) return;
    timer = setTimeout(run, delay());
  };

  async function run() {
    timer = null;
    if (stopped) return;
    if (running) {
      again = true;
      return;
    }
    running = true;
    again = false;
    const served = waiting;
    waiting = [];
    const request = new AbortController();
    inFlight = request;
    const started = Date.now();
    const callOff = startDeadline(request, allowed);
    let result;
    try {
      result = await tick({ active, signal: request.signal });
    } catch {
      // A tick reports its own failures; a throw must not end the loop.
    } finally {
      callOff();
      inFlight = null;
      // Timed out: more time next time. Answered: back towards `timeoutMs`, but
      // never to less than twice what this answer needed.
      if (request.signal.aborted) {
        allowed = Math.min(allowed * 2, timeoutMs * MAX_STRETCH);
      } else if (result !== SKIPPED) {
        allowed = Math.min(allowed, Math.max(timeoutMs, 2 * (Date.now() - started)));
      }
      running = false;
      served.forEach((resolve) => resolve());
    }
    if (stopped) return;
    // `again` is a poke() made during that poll: it is served even while the
    // tab is hidden (someone asked for it).
    if (again) {
      clear();
      run();
    } else {
      schedule();
    }
  }

  const onVisibility = () => {
    if (stopped) return;
    if (hidden()) {
      clear();
    } else if (!running) {
      clear();
      run();
    }
  };

  doc?.addEventListener?.('visibilitychange', onVisibility);
  if (hidden()) {
    // Nothing until the tab is shown.
  } else {
    run();
  }

  return {
    poke() {
      if (stopped) return Promise.resolve();
      const done = new Promise((resolve) => waiting.push(resolve));
      if (running) {
        again = true;
      } else {
        clear();
        run();
      }
      return done;
    },
    stop() {
      stopped = true;
      clear();
      inFlight?.abort();
      waiting.forEach((resolve) => resolve());
      waiting = [];
      doc?.removeEventListener?.('visibilitychange', onVisibility);
    },
    active,
    allowedMs: () => allowed, // the time the next request gets
  };
}

// One shared poll for an endpoint several components read (/api/metrics/system
// is shown by the sidebar, the dashboard and the Monitor page). The loop runs
// while at least one component is subscribed; each new subscriber gets the
// last answer at once instead of a request of its own.
//
// `load({ signal })` resolves to the new snapshot (give `signal` to fetch, as in
// startPoll); a throw keeps the last data and sets `error`.
// Snapshot: { data, error } (data null until the first good answer).
export function createSharedPoll(load, intervalMs, opts = {}) {
  let snapshot = { data: null, error: null };
  const listeners = new Set();
  let poller = null;

  const set = (next) => {
    if (next.data === snapshot.data && next.error === snapshot.error) return;
    snapshot = next;
    listeners.forEach((l) => l());
  };

  const tick = async ({ active, signal }) => {
    try {
      const data = await load({ signal });
      if (active()) set({ data, error: null });
    } catch (err) {
      if (active()) set({ data: snapshot.data, error: err?.message || String(err) });
    }
  };

  return {
    subscribe(listener) {
      listeners.add(listener);
      if (!poller) poller = startPoll(tick, intervalMs, opts);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0 && poller) {
          // Nobody shows it any more: stop, and start from nothing next time
          // rather than show an answer of unknown age.
          poller.stop();
          poller = null;
          snapshot = { data: null, error: null };
        }
      };
    },
    getSnapshot: () => snapshot,
    refresh: () => poller?.poke(),
  };
}
