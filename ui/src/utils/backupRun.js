// Running a backup from the UI: the one path every "Run Backup" button uses.
//
// POST /api/backup/run starts scripts/backup.sh as a job on the server and streams
// its output (SSE). It answers 200 as soon as the run starts, so whether the run
// worked is the stream's last line: "✓ Backup complete" or "✗ ...". The run does
// not depend on the stream: if the page goes away the backup carries on, and
// GET /api/backup/job[/stream] shows it again.

import { errorDetail } from './apiErrors.js';
import { withReadLimit } from './readLimit.js';
import { readSSE } from './sse.js';
import { backupResultNotice, newestCountedRun, HISTORY_MAX, RESULT_RUNS } from './backupStatus.js';

// The backup job the server knows about ({status, result, log, ...}), or null when
// none has run since the API started or it cannot be read.
export async function getBackupJob() {
  try {
    return await withReadLimit(async (signal) => {
      const res = await fetch('/api/backup/job?n=0', { signal });
      if (!res.ok) return null;
      return (await res.json()).job ?? null;
    });
  } catch {
    return null;
  }
}

// What the stream's lines say about the run: { tone, text, items } once it has a
// result, or null when the stream ended without one (the connection dropped).
async function noticeFor(lines) {
  const last = lines[lines.length - 1] ?? '';
  if (last.startsWith('✗')) {
    return { tone: 'fail', text: last.replace(/^✗\s*/, ''), items: [] };
  }
  if (last.startsWith('✓')) {
    // "Backup complete" whenever backup.sh exited 0, skips included: the run as
    // GET /api/backup/history describes it says whether anything was skipped. That is
    // the newest run not dated in the future: one written while the clock was ahead
    // stays on top of the history, and is not the run that just ended.
    let run = null;
    try {
      const ask = (n) => withReadLimit(async (signal) => {
        const hist = await fetch(`/api/backup/history?n=${n}`, { signal });
        return hist.ok ? ((await hist.json()).backups ?? []) : null;
      });
      let runs = await ask(RESULT_RUNS);
      // All of them dated in the future (rare): look through every run the API lists.
      if (runs?.length === RESULT_RUNS && !newestCountedRun(runs)) runs = await ask(HISTORY_MAX);
      run = runs ? newestCountedRun(runs) : null;
    } catch {
      // backupResultNotice says the run could not be read
    }
    return backupResultNotice(run);
  }
  return null;
}

// The notice for a request to start (or follow) a backup that got no answer.
// POST /api/backup/run may have reached the server, so the run is not said to
// be missing either; one that is going now is said to be running.
async function notStarted(attach, err) {
  const job = await getBackupJob();
  if (job?.status === 'running') {
    return { tone: 'warn', text: 'A backup is running on the server, but its output could not be followed. Open or reload Settings > Backups to follow it.', items: [], unknown: true };
  }
  const why = `no answer came (${String(err?.message ?? '').replace(/[.\s]+$/, '') || 'no reason given'})`;
  return attach
    ? { tone: 'fail', text: `Could not follow the running backup: ${why}.`, items: [], unknown: true }
    : { tone: 'warn', text: `The backup may not have started: ${why}. Check Backups for a new run before running it again.`, items: [], unknown: true };
}

// Start a backup (`attach`: follow the one already running instead) and resolve
// with { lines, notice } when it ends. `onLine` gets each output line as it comes;
// `onStarted` is called once the server has started the run (not with `attach`).
// It does not reject: a refused start or a lost stream is a 'fail' or 'warn' notice,
// with `unknown` set, as it does not say how the run went.
export async function runBackup({ onLine, onStarted, attach = false } = {}) {
  const lines = [];
  const take = (line) => { lines.push(line); if (onLine) onLine(line); };
  let res = null;
  try {
    res = attach
      ? await fetch('/api/backup/job/stream')
      : await fetch('/api/backup/run', { method: 'POST' });
    if (!res.ok) {
      const why = await errorDetail(res, `HTTP ${res.status}`);
      return { lines, notice: { tone: 'fail', text: `${attach ? 'Could not follow the running backup' : 'Backup not started'}: ${why}`, items: [], unknown: true } };
    }
    if (!attach) onStarted?.();
    await readSSE(res, take);
  } catch (err) {
    // No answer to the request at all: no stream, and perhaps no run. Only a run
    // the server says is going now can be this one; a result it holds is an
    // earlier run's.
    if (!res) return { lines, notice: await notStarted(attach, err) };
    // The stream broke; the run may still be going on the server.
    take(`(connection lost: ${err.message})`);
  }
  const notice = await noticeFor(lines);
  if (notice) return { lines, notice };
  const job = await getBackupJob();
  if (job?.status === 'running') {
    return { lines, notice: { tone: 'warn', text: 'The backup is still running on the server, but its output was lost. Open or reload Settings > Backups to follow it.', items: [], unknown: true } };
  }
  if (job?.result) return { lines, notice: (await noticeFor([job.result])) };
  return { lines, notice: { tone: 'warn', text: 'The backup stream ended without a result; check Backups for the run and its MANIFEST.txt.', items: [], unknown: true } };
}
