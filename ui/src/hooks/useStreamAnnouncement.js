import { useCallback, useState } from 'react';

// What a screen reader hears about a followed log stream. A stream has to stay
// live this long to count: the one of a stopped container opens, sends its last
// lines and ends, every 2 s.
const STEADY_MS = 5000;
export const LOST_TEXT = 'Log stream disconnected, reconnecting';
const BACK_TEXT = 'Log stream live again';
// Services whose stream should stay open. Not "starting": until the new container
// runs, the old one's stream sends its last lines and ends.
export const STREAMING = new Set(['running', 'degraded']);

// `announcement` is the text for a LiveStatus ('' is silent). `watch(isExpected)`
// starts over for a new stream: give each of followLogStream's statuses to
// onStatus() and call stop() when the stream is closed. `isExpected()` says
// whether the service's stream should be open now; silent otherwise are the
// first connect, each retry, and a stream that ends because its service is not
// running. A service that stops after a steady stream is news.
export function useStreamAnnouncement() {
  const [announcement, setAnnouncement] = useState(''); // only changes

  const watch = useCallback((isExpected) => {
    let steady = false; // this stream has stayed live for STEADY_MS
    let lost = false; // LOST_TEXT said, BACK_TEXT not yet
    let timer = null;
    setAnnouncement('');
    return {
      onStatus(next) {
        clearTimeout(timer);
        if (next === 'live') {
          timer = setTimeout(() => {
            steady = true;
            if (lost) setAnnouncement(BACK_TEXT);
            lost = false;
          }, STEADY_MS);
        } else if (!lost && (steady || isExpected())) {
          lost = true;
          setAnnouncement(LOST_TEXT);
        }
      },
      stop: () => clearTimeout(timer),
    };
  }, []);

  return [announcement, watch];
}
