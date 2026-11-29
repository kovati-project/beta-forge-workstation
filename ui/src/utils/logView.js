// Pure helpers for the Monitor > Logs tab (LogViewerSection).
//
// The stream (GET /api/services/{name}/logs/stream) sends each log line as the
// plain text of one SSE `data:` field, not JSON, and GET /api/services/{name}/logs
// answers {"logs": [...]}. Lines are shown as text, never as HTML: a container can
// print anything, including markup.

export const MAX_LINES = 500;       // lines kept in the panel
export const BACKFILL_LINES = 200;  // loaded first, and replayed (then de-duplicated) on a reconnect

// Reconnect delays in ms: 2s, 4s, 8s, 16s, then 30s.
export function reconnectDelay(attempt) {
  return Math.min(30000, 2000 * 2 ** Math.max(0, attempt));
}

export function getLogLevel(line) {
  const up = line.toUpperCase();
  if (up.includes('ERROR') || line.includes('❌')) return 'ERROR';
  if (up.includes('WARN') || line.includes('⚠')) return 'WARN';
  if (up.includes('INFO') || line.includes('ℹ')) return 'INFO';
  return 'DEBUG';
}

const escapeRegex = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// The grep box as a case-insensitive RegExp: null when empty. Text that is not a
// valid regular expression (a half-typed "(") is matched literally instead of
// throwing while the user is still typing.
export function compileGrep(text) {
  if (!text) return null;
  try {
    return new RegExp(text, 'i');
  } catch {
    return new RegExp(escapeRegex(text), 'i');
  }
}

// Lines to show: the level filter, then the grep filter.
export function filterLines(lines, level, grep) {
  return lines.filter((l) => (level === 'ALL' || getLogLevel(l.text) === level) && (!grep || grep.test(l.text)));
}

// `line` as [{text, match}] runs, the grep matches marked. Empty matches (a
// pattern such as "x*") are skipped so this always terminates.
export function highlightParts(line, grep) {
  if (!grep) return [{ text: line, match: false }];
  const re = new RegExp(grep.source, 'gi');
  const parts = [];
  let last = 0;
  let m;
  while ((m = re.exec(line)) !== null) {
    if (m[0] === '') {
      re.lastIndex += 1;
      continue;
    }
    if (m.index > last) parts.push({ text: line.slice(last, m.index), match: false });
    parts.push({ text: m[0], match: true });
    last = m.index + m[0].length;
  }
  if (last < line.length) parts.push({ text: line.slice(last), match: false });
  return parts.length ? parts : [{ text: line, match: false }];
}

// `prev` ({id, text}[]) plus `texts`, capped to the newest `max`; ids keep rising so
// a React key stays with its line when the oldest ones are dropped.
export function appendLines(prev, texts, nextId, max = MAX_LINES) {
  if (texts.length === 0) return { lines: prev, nextId };
  const added = texts.map((text, i) => ({ id: nextId + i, text }));
  const lines = [...prev, ...added];
  return { lines: lines.length > max ? lines.slice(-max) : lines, nextId: nextId + texts.length };
}
