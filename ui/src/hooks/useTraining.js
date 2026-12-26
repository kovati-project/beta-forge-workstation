import { useEffect, useRef, useState } from 'react';
import { followLogStream } from '../utils/logTail';
import { useStreamAnnouncement } from './useStreamAnnouncement';

const LOG_STREAM_LINES = 200; // kept, and asked for on each (re)connect
const NO_LINES = { lines: [], total: 0 };

// Follow a service's log stream: `lines` (strings, oldest first, at most 200),
// `firstSeq` (the sequence number of lines[0], so a line's React key can be
// firstSeq + index and stays put as the window slides), `error` while
// disconnected, `announcement` for a screen reader (useStreamAnnouncement: a
// loss is said once, however often the stream flaps), and `containerRef` for
// the element to keep scrolled to the bottom (unless autoScrollRef.current is
// false). The lines start over when the service changes; a dropped stream
// reconnects after a back-off (2 s ... 30 s) and the replayed tail is not shown
// twice (#287).
export function useLogStream(serviceName) {
  // Tagged with the service it belongs to: lines of the previous service are
  // never shown for the new one.
  const [log, setLog] = useState({ service: serviceName, lines: [], total: 0 });
  const [errorState, setErrorState] = useState({ service: serviceName, error: null });
  const [announcement, watch] = useStreamAnnouncement();
  const autoScrollRef = useRef(true);
  const containerRef = useRef(null);

  useEffect(() => {
    if (!serviceName) return undefined;
    const setError = (error) => setErrorState({ service: serviceName, error });

    // Whether the service should be up is the caller's to judge.
    const news = watch(() => true);

    const stop = followLogStream(serviceName, {
      tail: LOG_STREAM_LINES,
      keep: LOG_STREAM_LINES,
      onLine: (line) => setLog((prev) => {
        const base = prev.service === serviceName ? prev : NO_LINES;
        return {
          service: serviceName,
          lines: [...base.lines, line].slice(-LOG_STREAM_LINES),
          total: base.total + 1,
        };
      }),
      onStatus: (status) => {
        setError(status === 'live' ? null : 'Log stream disconnected, reconnecting...');
        news.onStatus(status);
      },
    });
    return () => {
      news.stop();
      stop();
    };
  }, [serviceName, watch]);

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
    announcement,
    autoScrollRef,
    containerRef,
  };
}
