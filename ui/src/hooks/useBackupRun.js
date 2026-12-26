import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { getBackupJob, runBackup } from '../utils/backupRun.js';
import { useDialogs } from './useDialogs.js';

export const BACKUP_CONFIRM_TITLE = 'Run a backup now?';
export const BACKUP_CONFIRM = 'It backs up volumes, service data, databases '
  + 'and configs to the backup destination and can take several minutes.';

// The run outputs (BackupRunOutput) with a run in them that are on screen now. The
// page that asked for a run says how it ended also after the user left it, unless
// the run is on screen elsewhere: another page follows a run too, but may have its
// output on a tab that is not open. While the page is there, it may take a result
// it cannot show (still loading, another tab): left before an output has had that
// result (`shownResults`), it says it then.
const onScreen = new Set();
const shownResults = new WeakSet();
export function useRunOnScreen(shown, notice) {
  useLayoutEffect(() => { if (notice) shownResults.add(notice); }, [notice]);
  useLayoutEffect(() => {
    if (!shown) return undefined;
    const me = {};
    onScreen.add(me);
    return () => { onScreen.delete(me); };
  }, [shown]);
}

// Remembers across a reload of this tab which run its user started, by the job's
// start time: the page that follows that run afterwards then speaks for it. Storage
// can throw (blocked, full), and a backup must run all the same.
const STARTED_KEY = 'backup_started';
const rememberRun = async () => {
  const job = await getBackupJob();
  if (job?.status !== 'running' || !job.started) return;
  try { sessionStorage.setItem(STARTED_KEY, job.started); } catch { /* no notice after a reload */ }
};
const isRemembered = (job) => {
  try { return Boolean(job.started) && sessionStorage.getItem(STARTED_KEY) === job.started; } catch { return false; }
};
let spokenFor = false; // one page at a time says how the user's run ended

// The state behind every "Run Backup" button: asks first, streams the run's log,
// and keeps the log and its result ({ tone, text, items }) after it ends. If a
// backup is already running on the server when the page opens, it follows that
// one. `onFinished` runs after each run ends (to reload the history).
export function useBackupRun({ onFinished } = {}) {
  const [running, setRunning] = useState(false);
  const [lines, setLines] = useState([]);
  const [notice, setNotice] = useState(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);
  const busy = useRef(false);
  const alive = useRef(true);
  const owed = useRef(null); // the result this page speaks for, taken while it was there
  const { confirm, notifyIfGone } = useDialogs();

  // Said only when this page is gone (notifyIfGone) and no output shows a run.
  const say = useCallback((notice) => {
    // null: the server's result line says neither way (backupRun.js).
    const { tone, text, items = [] } = notice || {};
    if (onScreen.size === 0 && text && tone !== 'ok') {
      const what = /^(the )?backup\b/i.test(text) ? text : `Backup: ${text}`;
      notifyIfGone([what, items.join('; ')].filter(Boolean).join(' '), { kind: tone === 'fail' ? 'error' : 'warning' });
    }
  }, [notifyIfGone]);

  // `attach`: the job on the server to follow, instead of starting one.
  const go = useCallback(async (attach) => {
    if (busy.current) return;
    busy.current = true;
    const speaks = !attach || (isRemembered(attach) && !spokenFor);
    if (speaks) spokenFor = true;
    setRunning(true);
    setLines([]);
    setNotice(null);
    const result = await runBackup({
      attach: Boolean(attach),
      onStarted: rememberRun,
      onLine: (line) => { if (alive.current) setLines((prev) => [...prev, line]); },
    });
    busy.current = false;
    if (speaks) spokenFor = false;
    if (!alive.current) {
      if (speaks) say(result.notice);
      return;
    }
    if (speaks) owed.current = result.notice;
    setNotice(result.notice);
    setRunning(false);
    if (finished.current) await finished.current(result);
  }, [say]);

  const start = useCallback(async () => {
    if (busy.current) return;
    if (!(await confirm({ title: BACKUP_CONFIRM_TITLE, message: BACKUP_CONFIRM, confirmLabel: 'Run backup' }))) return;
    go(null);
  }, [go, confirm]);

  useEffect(() => {
    alive.current = true;
    getBackupJob().then((job) => {
      if (alive.current && job?.status === 'running') go(job);
    });
    return () => {
      alive.current = false;
      if (owed.current && !shownResults.has(owed.current)) say(owed.current);
    };
  }, [go, say]);

  return { running, lines, notice, start };
}
