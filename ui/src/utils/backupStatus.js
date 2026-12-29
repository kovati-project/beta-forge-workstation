// How a backup run (or the config's `last_backup`) is shown.
//
// The API's `status` is success | fail | incomplete. backup.sh's skips (a source that
// is not present, a database container that is not running, ...) are not failures,
// so a run with skips still has status "success"; `skipped` lists them. Showing
// that as plain "success" hides that part of the system was not backed up, so it
// gets its own state.

// { kind: 'success' | 'skipped' | 'fail' | 'incomplete', icon, label, title }
export function backupState(backup) {
  const failed = Array.isArray(backup?.failed) ? backup.failed : [];
  const skipped = Array.isArray(backup?.skipped) ? backup.skipped : [];
  const status = backup?.status;

  if (status === 'success') {
    if (skipped.length > 0) {
      return {
        kind: 'skipped',
        icon: '!',
        label: `completed with ${skipped.length} skipped`,
        title: `Skipped: ${skipped.join('; ')}`,
      };
    }
    return { kind: 'success', icon: '✓', label: 'success', title: undefined };
  }
  if (status === 'unreadable') {
    return {
      kind: 'unreadable',
      icon: '✗',
      label: 'unreadable',
      title: 'The run could not be read: see the loadout-manager log',
    };
  }
  if (status === 'incomplete') {
    return {
      kind: 'incomplete',
      icon: '✗',
      label: 'incomplete',
      title: 'No complete manifest: still running, or the script died before the end',
    };
  }
  return {
    kind: 'fail',
    icon: '✗',
    label: status && status !== 'fail' ? String(status) : 'failed',
    title: failed.length > 0 ? `Failed: ${failed.join(', ')}` : undefined,
  };
}

// Shown for a run the API flags `future_dated` when it gives no `future_note` (FUTURE_NOTE
// in loadout-manager/api/backup.py says the same).
export const FUTURE_NOTE = 'This run is dated in the future (the clock was ahead when it was written), '
  + 'so it is not counted as the last backup or for the overdue check.';

// The newest run that counts, of a history list (newest first): the first one not
// flagged `future_dated`, as GET /api/backup/config's `last_backup`; null if none.
export function newestCountedRun(runs) {
  return (Array.isArray(runs) ? runs : []).find((r) => r && !r.future_dated) ?? null;
}

// How many runs the result of "Run Backup" is looked for among first (runs dated in
// the future, which newestCountedRun passes over, are few).
export const RESULT_RUNS = 10;

const HOUR = 3600;

const count = (n, unit) => `${n} ${unit}${n === 1 ? '' : 's'}`;

// "20 minutes", "5 hours", "3 days": how long ago, rounded down. Hours round up once
// past `limit`, so an age over the limit never reads as the limit itself.
function duration(seconds, limit = Infinity) {
  if (seconds < 60) return 'less than a minute';
  if (seconds < HOUR) return count(Math.floor(seconds / 60), 'minute');
  if (seconds >= 48 * HOUR) return count(Math.floor(seconds / (24 * HOUR)), 'day');
  return count((seconds > limit ? Math.ceil : Math.floor)(seconds / HOUR), 'hour');
}

// What is wrong with the backups, from GET /api/backup/config's `health` (the verdict the
// Prometheus alerts and healthcheck.sh also go by). [] when all is well, or when the API
// does not report it. Each item: { key, title, text }.
// `runsError` is the answer's `runs_error`: the backup folder could not be listed. It is
// said in place of "No backup data", which is only what follows from it.
export function backupProblems(health, runsError = null) {
  if (runsError) return [{ key: 'runs_error', title: 'Backups cannot be listed', text: runsError }];
  if (!health) return [];
  if (!health.data_available) {
    return [{
      key: 'no_data',
      title: 'No backup data',
      text: 'No finished backup run could be read, so nothing shows that the data is backed up.',
    }];
  }
  const problems = [];
  if (health.failed) {
    problems.push({
      key: 'failed',
      title: 'Backup failed',
      text: `The last finished run, ${duration(health.last_run_age_seconds, health.overdue_after_seconds)} ago, did not succeed. See its MANIFEST.txt.`,
    });
  }
  if (health.overdue) {
    const limit = duration(health.overdue_after_seconds);
    problems.push({
      key: 'overdue',
      title: 'Backup overdue',
      text: health.last_success_age_seconds === null
        ? 'No backup run has succeeded.'
        : `The last successful run was ${duration(health.last_success_age_seconds, health.overdue_after_seconds)} ago; the limit is ${limit}.`,
    });
  }
  return problems;
}

// What the Operations panel says when "Start Backup" finishes. The run's stream
// ends "Backup complete" whenever backup.sh exited 0, skips included, so the
// message is built from the run the API describes afterwards (`run`: an item of
// GET /api/backup/history, or null when that could not be read).
//
// { tone: 'ok' | 'warn' | 'fail', text, items } - `items` are the skipped or failed lines.
export function backupResultNotice(run) {
  const seeManifest = 'See Backups for the run and its MANIFEST.txt.';
  if (!run) {
    return {
      tone: 'warn',
      text: `Backup finished, but the run could not be read to check for skipped items. ${seeManifest}`,
      items: [],
    };
  }
  const st = backupState(run);
  const failed = Array.isArray(run.failed) ? run.failed : [];
  const skipped = Array.isArray(run.skipped) ? run.skipped : [];
  if (st.kind === 'success') return { tone: 'ok', text: `Backup complete. ${seeManifest}`, items: [] };
  if (st.kind === 'skipped') {
    return {
      tone: 'warn',
      text: `Backup completed with ${skipped.length} skipped (not backed up):`,
      items: skipped,
    };
  }
  if (st.kind === 'unreadable') {
    return { tone: 'warn', text: `Backup finished, but its run could not be read. ${seeManifest}`, items: [] };
  }
  if (st.kind === 'incomplete') {
    return { tone: 'warn', text: `Backup finished, but its run has no manifest yet. ${seeManifest}`, items: [] };
  }
  return { tone: 'fail', text: 'Backup finished with failures:', items: failed };
}

// Settings > Backups shows the history a page at a time. GET /api/backup/history
// takes n (1..HISTORY_MAX) and gives no total, so one run more than is shown is
// asked for: it says whether there are older ones.
export const HISTORY_PAGE = 10;
export const HISTORY_MAX = 1000; // MAX_HISTORY_RUNS in loadout-manager/api/backup.py

export const historyRequest = (shown) => Math.min(shown + 1, HISTORY_MAX);

// What to show of the runs that request answered with. At HISTORY_MAX no extra run
// can be asked for, so a full answer is not called "all".
export function historyView(runs, shown) {
  const rows = runs.slice(0, shown);
  const hasMore = runs.length > shown && shown < HISTORY_MAX;
  let heading = 'History';
  if (rows.length > 0) {
    heading += hasMore || rows.length === HISTORY_MAX ? ` (last ${rows.length})` : ` (all ${rows.length})`;
  }
  return { rows, hasMore, heading };
}
