// A log panel that loads the last lines with GET /api/services/{name}/logs?n=N and
// then follows /logs/stream?tail=M would show the lines of the overlap twice. Both
// endpoints ask Docker for timestamps, so every line starts with a fixed-width
// RFC 3339 nano timestamp, and the overlap is exactly the streamed lines that are
// not newer than the last line already shown.

export const BACKFILL_LINES = 200; // loaded first; the stream replays (and de-duplicates) the same tail
export const MAX_LINES = 500; // lines the log viewer keeps, and saves with Download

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

// The filter box of the log viewer. What is typed is matched literally and
// case-insensitively: it runs against every line on each keystroke, so a user
// regular expression such as (a+)+$ could freeze the tab (#287). Text written
// as /pattern/ is a regular expression, unless it is longer than
// MAX_GREP_PATTERN, has a quantified group inside a quantified group (the shape
// of catastrophic backtracking), or does not compile: then it too is taken
// literally. null for an empty filter. Global, so the viewer can walk the
// matches to highlight them; use line.search(re) to test.
export const MAX_GREP_PATTERN = 200;
const NESTED_QUANTIFIER = /\([^()]*[*+}][^()]*\)\s*[*+{]/;
const literal = (text) => new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');

export function compileGrep(text) {
  if (!text) return null;
  const m = /^\/(.+)\/$/.exec(text);
  if (!m) return literal(text);
  const pattern = m[1];
  if (pattern.length > MAX_GREP_PATTERN || NESTED_QUANTIFIER.test(pattern)) return literal(text);
  try {
    return new RegExp(pattern, 'gi');
  } catch {
    return literal(text);
  }
}

// A sliding window of log lines with a sequence number each ({ seq, text }), so
// a line keeps its React key while older lines drop off the front (key={idx}
// re-rendered every line on each new one, #287). `prev` is the current window.
export function appendLines(prev, lines, max) {
  let seq = prev.length > 0 ? prev[prev.length - 1].seq + 1 : 0;
  const next = prev.concat(lines.map((text) => ({ seq: seq++, text })));
  return next.length > max ? next.slice(-max) : next;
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

// Follow /api/services/{name}/logs/stream?tail=`tail` and call onLine(text) with
// each new line. The stream replays its tail on every (re)connect; lines already
// shown (`shown`, then whatever onLine was given, the last `keep` of them) are
// dropped by timestamp. EventSource would reconnect by itself and replay that
// tail every time; instead an error closes it and a new one is opened after
// reconnectDelay (2s, 4s ... 30s; back to 2s once a connection opens), so a dead
// service costs one request every 30 seconds. onStatus('live') when a
// connection opens, onStatus('reconnecting') when it drops. Returns stop(),
// which closes the stream and cancels a pending reconnect; nothing is called
// after it.
export function followLogStream(serviceName, { tail, keep = MAX_LINES, shown: initial = [], onLine, onStatus }) {
  let stopped = false;
  let source = null;
  let timer = null;
  let attempt = 0;
  let shown = initial.slice(-keep);

  const connect = () => {
    timer = null;
    if (stopped) return;
    const isReplay = createReplayFilter(shown);
    const es = new EventSource(`/api/services/${encodeURIComponent(serviceName)}/logs/stream?tail=${tail}`);
    source = es;
    es.onopen = () => {
      if (stopped) return;
      attempt = 0;
      onStatus?.('live');
    };
    es.onmessage = (event) => {
      if (stopped || isReplay(event.data)) return;
      shown = [...shown, event.data].slice(-keep);
      onLine(event.data);
    };
    es.onerror = () => {
      es.close();
      source = null;
      if (stopped) return;
      onStatus?.('reconnecting');
      timer = setTimeout(connect, reconnectDelay(attempt));
      attempt += 1;
    };
  };

  connect();
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    timer = null;
    if (source) source.close();
    source = null;
  };
}
