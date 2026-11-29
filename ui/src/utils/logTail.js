// A log panel that loads the last lines with GET /api/services/{name}/logs?n=N and
// then follows /logs/stream?tail=M would show the lines of the overlap twice. Both
// endpoints ask Docker for timestamps, so every line starts with a fixed-width
// RFC 3339 nano timestamp, and the overlap is exactly the streamed lines that are
// not newer than the last line already shown.

const TIMESTAMP = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z)(?:\s|$)/;

// The timestamp a log line starts with, or null.
export function logTimestamp(line) {
  const m = TIMESTAMP.exec(typeof line === 'string' ? line : '');
  return m ? m[1] : null;
}

// The timestamp of the newest line in `lines` that has one (null when none does).
export function lastLogTimestamp(lines) {
  for (let i = (lines || []).length - 1; i >= 0; i--) {
    const ts = logTimestamp(lines[i]);
    if (ts) return ts;
  }
  return null;
}

// Filter for the first lines of a stream. Call it with each streamed line; it
// returns true while the line is a replay of something already shown. It stops
// filtering at the first line that is newer, so later lines are never dropped.
// A line without a timestamp, or with a timestamp of another width, is never
// treated as a replay (when in doubt, show it twice rather than lose it).
export function createReplayFilter(shownLines) {
  let since = lastLogTimestamp(shownLines);
  return (line) => {
    if (since === null) return false;
    const ts = logTimestamp(line);
    if (ts !== null && ts.length === since.length && ts <= since) return true;
    since = null;
    return false;
  };
}
