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
//
// `intervalMs` is a number or a function returning one (read before each wait).
export function startPoll(tick, intervalMs, { doc = globalThis.document } = {}) {
  let stopped = false;
  let running = false;
  let again = false;
  let timer = null;
  let waiting = []; // poke()s not yet served by a poll that started after them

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
    try {
      await tick({ active });
    } catch {
      // A tick reports its own failures; a throw must not end the loop.
    } finally {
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
      waiting.forEach((resolve) => resolve());
      waiting = [];
      doc?.removeEventListener?.('visibilitychange', onVisibility);
    },
    active,
  };
}

// One shared poll for an endpoint several components read (/api/metrics/system
// is shown by the sidebar, the dashboard and the Monitor page). The loop runs
// while at least one component is subscribed; each new subscriber gets the
// last answer at once instead of a request of its own.
//
// `load()` resolves to the new snapshot; a throw keeps the last data and sets
// `error`. Snapshot: { data, error } (data null until the first good answer).
export function createSharedPoll(load, intervalMs, opts = {}) {
  let snapshot = { data: null, error: null };
  const listeners = new Set();
  let poller = null;

  const set = (next) => {
    if (next.data === snapshot.data && next.error === snapshot.error) return;
    snapshot = next;
    listeners.forEach((l) => l());
  };

  const tick = async ({ active }) => {
    try {
      const data = await load();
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
