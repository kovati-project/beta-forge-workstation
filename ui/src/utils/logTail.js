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

// The filter box of the log viewer: a case-insensitive regular expression, or, when
// what was typed is not a valid one (an unfinished "(" or "["), the same text taken
// literally, so typing a pattern never throws. null for an empty filter. Global, so
// the viewer can walk the matches to highlight them; use line.search(re) to test.
export function compileGrep(text) {
  if (!text) return null;
  try {
    return new RegExp(text, 'gi');
  } catch {
    return new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  }
}

// [{ text, match }] pieces of `line` split at the matches of `re` (from compileGrep).
export function splitMatches(line, re) {
  if (!re) return [{ text: line, match: false }];
  const parts = [];
  let last = 0;
  re.lastIndex = 0;
  let m;
  while ((m = re.exec(line)) !== null) {
    if (m[0] === '') { re.lastIndex += 1; continue; }
    if (m.index > last) parts.push({ text: line.slice(last, m.index), match: false });
    parts.push({ text: m[0], match: true });
    last = m.index + m[0].length;
  }
  if (last < line.length) parts.push({ text: line.slice(last), match: false });
  return parts.length > 0 ? parts : [{ text: line, match: false }];
}

// Delay before reconnect attempt number `attempt` (0 = the first) of the log stream, in
// ms: 2s, 4s, 8s, 16s, then 30s.
export function reconnectDelay(attempt) {
  return Math.min(30000, 2000 * 2 ** Math.max(0, attempt));
}
