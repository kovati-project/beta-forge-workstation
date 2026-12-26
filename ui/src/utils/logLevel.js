// The level of a log line, decided the way the API decides it for
// GET /api/operations/logs (loadout-manager/api/operations.py, _parse_logs and
// _log_level), so the log viewer and the Operations page agree on what an
// error is. Keep the two in step: ui/tests/logLevelCases.json is checked
// against both (ui/tests/logLevel.test.mjs and
// loadout-manager/tests/test_log_level_cases.py).
//
// A level is a whole word in capitals (ERROR, not "errors" or "error_count=0"
// or "Error"), or a level=... field in any case; the first one in the line
// wins. Color codes and Docker's timestamp are removed first. A line with
// neither is UNKNOWN.

// Python's \w in a str pattern is any letter, any number or "_"; JavaScript's
// \b only knows ASCII, so the word edges are spelled out.
const WORD = String.raw`[\p{L}\p{N}_]`;
const edge = (body) => new RegExp(String.raw`(?<!${WORD})${body}(?!${WORD})`, 'u');

const LOG_TS = /^\p{Nd}{4}-\p{Nd}{2}-\p{Nd}{2}T[\p{Nd}:.]+Z\s?/u; // _LOG_TS
// eslint-disable-next-line no-control-regex -- the escape character of a color code
const ANSI = /\x1b\[[0-9;]*[A-Za-z]/g; // _ANSI
const LEVEL_WORD = edge('(CRITICAL|FATAL|ERROR|WARNING|WARN|INFO|DEBUG)'); // _LEVEL_WORD
const LEVEL_KV = new RegExp(
  String.raw`(?<!${WORD})level="?(critical|fatal|error|warning|warn|info|debug)(?!${WORD})`, 'iu',
); // _LEVEL_KV

// CRITICAL, FATAL, ERROR, WARNING, INFO, DEBUG or UNKNOWN.
export function logLevel(line) {
  const message = String(line ?? '').replace(ANSI, '').trimEnd().replace(LOG_TS, '');
  const m = LEVEL_WORD.exec(message) || LEVEL_KV.exec(message);
  if (!m) return 'UNKNOWN';
  const level = m[1].toUpperCase();
  return level === 'WARN' ? 'WARNING' : level;
}

// The log viewer's filter buttons (and line colors) group the levels:
// CRITICAL and FATAL are errors, DEBUG and UNKNOWN show only under ALL.
const VIEWER_LEVEL = { CRITICAL: 'ERROR', FATAL: 'ERROR', ERROR: 'ERROR', WARNING: 'WARN', INFO: 'INFO' };

// ERROR, WARN, INFO or DEBUG.
export function viewerLevel(line) {
  return VIEWER_LEVEL[logLevel(line)] ?? 'DEBUG';
}
