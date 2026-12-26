import { useCallback, useEffect, useRef, useState } from 'react';
import { POLL_TIMEOUT_MS, SKIPPED, startDeadline, startPoll } from '../utils/poll';

// Data for a panel that loads on mount and can be loaded again (#287).
//
// `load(isCurrent)` fetches and applies the answer. After each await it must
// check `isCurrent()` before it sets state: that is false once the panel has
// unmounted or a newer load has started, so a late or older answer is dropped
// instead of replacing a newer one.
//
// With `pollMs` the load also repeats on the shared poll loop (utils/poll.js:
// one request at a time, nothing while the tab is hidden). `load(isCurrent,
// signal)` then gets a signal to give to fetch, on the poll and on reload()
// alike: a load with no answer after `timeoutMs` fails (longer after timeouts of the
// poll, for both). Without `pollMs`, `timeoutMs` puts the same deadline on the load
// on mount and on reload(); without either there is none and `signal` is undefined.
//
// Returns { reload, refreshing }: `reload()` loads now and resolves when that
// load has ended; `refreshing` is true while a reload() is running (give it to
// RefreshButton, which then does nothing on a click; the first load is the panel's own `loading`).
export function useRefreshable(load, { pollMs = null, timeoutMs } = {}) {
  const limit = timeoutMs ?? (pollMs ? POLL_TIMEOUT_MS : null);
  const loadRef = useRef(load);
  const waiting = useRef(new Set()); // the reload()s under a deadline
  const pollerRef = useRef(null);
  const seq = useRef(0);
  const mounted = useRef(true);
  const reloads = useRef(0);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    loadRef.current = load;
  });

  const run = useCallback(async (signal) => {
    seq.current += 1;
    const id = seq.current;
    const isCurrent = () => mounted.current && seq.current === id;
    try {
      await loadRef.current(isCurrent, signal);
    } catch (err) {
      // A load reports its own failures; this is one it did not catch.
      if (isCurrent()) console.error('Failed to load panel data:', err);
    }
  }, []);

  // At once, also while a poll is under way (whose older answer is then dropped).
  const loadNow = useCallback(async () => {
    if (!limit) return run();
    const request = new AbortController();
    const callOff = startDeadline(request, pollerRef.current?.allowedMs() ?? limit);
    waiting.current.add(request);
    try {
      return await run(request.signal);
    } finally {
      callOff();
      waiting.current.delete(request);
    }
  }, [run, limit]);

  useEffect(() => {
    mounted.current = true;
    const reloading = waiting.current;
    // No poll while a reload() is waiting: it would supersede the answer the user
    // asked for, and against a backend that does not answer, every time.
    const tick = ({ signal }) => (reloading.size ? SKIPPED : run(signal));
    const poller = pollMs ? startPoll(tick, pollMs, { timeoutMs: limit }) : null;
    pollerRef.current = poller;
    if (!poller) loadNow();
    return () => {
      mounted.current = false;
      seq.current += 1;
      poller?.stop();
      reloading.forEach((request) => request.abort());
    };
  }, [run, loadNow, pollMs, limit]);

  const reload = useCallback(async () => {
    reloads.current += 1;
    setRefreshing(true);
    try {
      await loadNow();
    } finally {
      reloads.current -= 1;
      if (mounted.current && reloads.current === 0) setRefreshing(false);
    }
  }, [loadNow]);

  return { reload, refreshing };
}
