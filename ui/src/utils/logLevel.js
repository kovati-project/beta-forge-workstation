// The level of a log line, decided the way the API decides it for
// GET /api/operations/logs (loadout-manager/api/operations.py, _parse_logs and
// _log_level), so the log viewer and the Operations page agree on what an
// error is. Keep the two in step: ui/tests/logLevelCases.json is checked
// against both (ui/tests/logLevel.test.mjs and
// loadout-manager/tests/test_log_level_cases.py).
//
// The level comes from, in this order: the prefix a service starts its lines
// with (nginx, klog, Jupyter, a Redis warning), the level field of a JSON line,
// a whole word in capitals (ERROR, not "errors", "error_count=0" or "Error"),
// a level=... field, and last a line that reports a crash (a traceback header,
// an exception, a panic). Color codes and Docker's timestamp are removed first.
// A line with none of these is UNKNOWN. Each line is judged on its own.

// Python's \w in a str pattern is any letter, any number or "_"; JavaScript's
// \b only knows ASCII, so the word edges are spelled out.
const WORD = String.raw`[\p{L}\p{N}_]`;
// The words in any ASCII case, spelled out: the i flag with u would also match
// non-ASCII letters (a long s for s), which the API's (?a) does not.
const anyCase = (words) => words.replace(/[a-z]/g, (c) => `[${c}${c.toUpperCase()}]`);

const LOG_TS = /^\p{Nd}{4}-\p{Nd}{2}-\p{Nd}{2}T[\p{Nd}:.]+Z ?/u; // _LOG_TS
// eslint-disable-next-line no-control-regex -- the escape character of a color code
const ANSI = /\x1b\[[0-9;]*[A-Za-z]/g; // _ANSI
const LEVEL_PREFIX = new RegExp('^(?:' + [ // _LEVEL_PREFIX
  String.raw`(?:[0-9]{4}/[0-9]{2}/[0-9]{2} [0-9:]{8} )?\[(emerg|alert|crit|error|warn|notice|info|debug)\] [0-9]+#[0-9]+:`,
  String.raw`([IWEF])[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]`,
  String.raw`\[([DIWEC]) [0-9]{4}-[0-9]{2}-[0-9]{2}`,
  String.raw`[0-9]+:[XCSM] [0-9]{1,2} [A-Z][a-z]{2} [0-9]{4} [0-9:.]+ (#)`,
].join('|') + ')', 'u');
const LEVEL_NAMES = `(${anyCase('critical|crit|fatal|panic|error|eror|warning|warn|info|debug')})`;
const LEVEL_JSON = new RegExp(
  String.raw`"(?:${anyCase('level|lvl|severity')})"[ \t]*:[ \t]*"${LEVEL_NAMES}"`, 'u',
); // _LEVEL_JSON
const LEVEL_WORD = new RegExp(
  String.raw`(?<!${WORD})(CRITICAL|FATAL|ERROR|WARNING|WARN|INFO|DEBUG|PANIC(?=:))(?!${WORD})`, 'u',
); // _LEVEL_WORD
const LEVEL_KV = new RegExp(
  String.raw`(?<![\p{L}\p{N}_?&])(?:${anyCase('level|lvl')})="?${LEVEL_NAMES}(?!${WORD})`, 'u',
); // _LEVEL_KV
const FAILURE = new RegExp(String.raw`^(?:\([A-Za-z0-9_.:\-]+ pid=[0-9]+\) )?(?:\[rank[0-9]+\]: )?` + '(?:' + [ // _FAILURE
  String.raw`Traceback \(most recent call last\):`,
  'panic:',
  'fatal error:',
  String.raw`thread '[^']*' (?:\([0-9]+\) )?panicked at`,
  String.raw`(?:[A-Za-z_][A-Za-z0-9_.]*\.)?(?:_*[A-Z][A-Za-z0-9_]*Error|(?:_*[A-Z][A-Za-z0-9_]*)?Exception)(?=:|[\s\x1c-\x1f\x85\ufeff]*$)`, // trimEnd() and Python's rstrip() differ
].join('|') + ')', 'u');
const LEVEL_ALIASES = {
  WARN: 'WARNING', EROR: 'ERROR', CRIT: 'CRITICAL', PANIC: 'FATAL',
  EMERG: 'FATAL', ALERT: 'CRITICAL', NOTICE: 'INFO', '#': 'WARNING',
  C: 'CRITICAL', F: 'FATAL', E: 'ERROR', W: 'WARNING', I: 'INFO', D: 'DEBUG',
};

// CRITICAL, FATAL, ERROR, WARNING, INFO, DEBUG or UNKNOWN.
export function logLevel(line) {
  const message = String(line ?? '').replace(ANSI, '').trimEnd().replace(LOG_TS, '');
  const m = LEVEL_PREFIX.exec(message)
    || (message.startsWith('{') && LEVEL_JSON.exec(message))
    || LEVEL_WORD.exec(message) || LEVEL_KV.exec(message);
  if (!m) return FAILURE.test(message) ? 'ERROR' : 'UNKNOWN';
  const level = m.slice(1).find(Boolean).toUpperCase();
  return LEVEL_ALIASES[level] ?? level;
}

// The log viewer's filter buttons (and line colors) group the levels:
// CRITICAL and FATAL are errors, DEBUG and UNKNOWN show only under ALL.
const VIEWER_LEVEL = { CRITICAL: 'ERROR', FATAL: 'ERROR', ERROR: 'ERROR', WARNING: 'WARN', INFO: 'INFO' };

// ERROR, WARN, INFO or DEBUG.
export function viewerLevel(line) {
  return VIEWER_LEVEL[logLevel(line)] ?? 'DEBUG';
}
