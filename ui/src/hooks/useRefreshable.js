import { useCallback, useEffect, useRef, useState } from 'react';
import { startPoll } from '../utils/poll';

// Data for a panel that loads on mount and can be loaded again (#287).
//
// `load(isCurrent)` fetches and applies the answer. After each await it must
// check `isCurrent()` before it sets state: that is false once the panel has
// unmounted or a newer load has started, so a late or older answer is dropped
// instead of replacing a newer one.
//
// With `pollMs` the load also repeats on the shared poll loop (utils/poll.js:
// one request at a time, nothing while the tab is hidden).
//
// Returns { reload, refreshing }: `reload()` loads now and resolves when that
// load has ended; `refreshing` is true while a reload() is running (use it to
// disable a Refresh button; the first load is the panel's own `loading`).
export function useRefreshable(load, { pollMs = null } = {}) {
  const loadRef = useRef(load);
  const seq = useRef(0);
  const mounted = useRef(true);
  const reloads = useRef(0);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    loadRef.current = load;
  });

  const run = useCallback(async () => {
    seq.current += 1;
    const id = seq.current;
    const isCurrent = () => mounted.current && seq.current === id;
    try {
      await loadRef.current(isCurrent);
    } catch (err) {
      // A load reports its own failures; this is one it did not catch.
      if (isCurrent()) console.error('Failed to load panel data:', err);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    const poller = pollMs ? startPoll(run, pollMs) : null;
    if (!poller) run();
    return () => {
      mounted.current = false;
      seq.current += 1;
      poller?.stop();
    };
  }, [run, pollMs]);

  const reload = useCallback(async () => {
    reloads.current += 1;
    setRefreshing(true);
    try {
      await run();
    } finally {
      reloads.current -= 1;
      if (mounted.current && reloads.current === 0) setRefreshing(false);
    }
  }, [run]);

  return { reload, refreshing };
}
