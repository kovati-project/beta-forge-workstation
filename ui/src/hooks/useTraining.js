import { useEffect, useRef, useState } from 'react';
import { createReplayFilter, reconnectDelay } from '../utils/logTail';

const LOG_STREAM_LINES = 200; // kept, and asked for on each (re)connect
const NO_LINES = { lines: [], total: 0 };

// Follow a service's log stream: `lines` (strings, oldest first, at most 200),
// `firstSeq` (the sequence number of lines[0], so a line's React key can be
// firstSeq + index and stays put as the window slides), `error` while
// disconnected, and `containerRef` for the element to keep scrolled to the
// bottom (unless autoScrollRef.current is false). The lines start over when
// the service changes; a dropped stream reconnects after a back-off (2 s ... 30 s)
// and the replayed tail is not shown twice (#287).
export function useLogStream(serviceName) {
  // Tagged with the service it belongs to: lines of the previous service are
  // never shown for the new one.
  const [log, setLog] = useState({ service: serviceName, lines: [], total: 0 });
  const [errorState, setErrorState] = useState({ service: serviceName, error: null });
  const autoScrollRef = useRef(true);
  const containerRef = useRef(null);

  useEffect(() => {
    if (!serviceName) return undefined;
    const setError = (error) => setErrorState({ service: serviceName, error });

    let cancelled = false;
    let source = null;
    let timer = null;
    let attempt = 0;
    let shown = [];

    const connect = () => {
      if (cancelled) return;
      const isReplay = createReplayFilter(shown);
      const es = new EventSource(
        `/api/services/${encodeURIComponent(serviceName)}/logs/stream?tail=${LOG_STREAM_LINES}`
      );
      source = es;
      es.onopen = () => {
        attempt = 0;
        if (!cancelled) setError(null);
      };
      es.onmessage = (event) => {
        if (cancelled || isReplay(event.data)) return;
        shown = [...shown, event.data].slice(-LOG_STREAM_LINES);
        setLog((prev) => {
          const base = prev.service === serviceName ? prev : NO_LINES;
          return {
            service: serviceName,
            lines: [...base.lines, event.data].slice(-LOG_STREAM_LINES),
            total: base.total + 1,
          };
        });
      };
      es.onerror = () => {
        es.close();
        source = null;
        if (cancelled) return;
        setError('Log stream disconnected, reconnecting...');
        timer = setTimeout(connect, reconnectDelay(attempt));
        attempt += 1;
      };
    };

    connect();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
      if (source) source.close();
    };
  }, [serviceName]);

  // Keep the newest line in view unless the user scrolled up.
  useEffect(() => {
    const el = containerRef.current;
    if (el && autoScrollRef.current) el.scrollTop = el.scrollHeight;
  }, [log]);

  const current = log.service === serviceName ? log : NO_LINES;
  return {
    lines: current.lines,
    firstSeq: current.total - current.lines.length,
    error: errorState.service === serviceName ? errorState.error : null,
    autoScrollRef,
    containerRef,
  };
}
