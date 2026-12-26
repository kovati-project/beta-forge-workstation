import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { getBackupJob, runBackup } from '../utils/backupRun.js';
import { useDialogs } from './useDialogs.js';

export const BACKUP_CONFIRM_TITLE = 'Run a backup now?';
export const BACKUP_CONFIRM = 'It backs up volumes, service data, databases '
  + 'and configs to the backup destination and can take several minutes.';

// The run outputs (BackupRunOutput) with a run in them that are on screen now. The
// page that asked for a run says how it ended also after the user left it, unless
// the run is on screen elsewhere: another page follows a run too, but may have its
// output on a tab that is not open.
const onScreen = new Set();
export function useRunOnScreen(shown) {
  useLayoutEffect(() => {
    if (!shown) return undefined;
    const me = {};
    onScreen.add(me);
    return () => { onScreen.delete(me); };
  }, [shown]);
}

// Remembers across a reload of this tab that its user started the running backup:
// the page that follows it afterwards then speaks for it. Storage can throw
// (blocked, full), and a backup must run all the same.
const STARTED_KEY = 'backup_started';
const startedHere = {
  get: () => { try { return sessionStorage.getItem(STARTED_KEY) !== null; } catch { return false; } },
  set: () => { try { sessionStorage.setItem(STARTED_KEY, '1'); } catch { /* no notice after a reload */ } },
  clear: () => { try { sessionStorage.removeItem(STARTED_KEY); } catch { /* it was never set */ } },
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
  const { confirm, notifyIfGone } = useDialogs();

  const go = useCallback(async (attach) => {
    if (busy.current) return;
    busy.current = true;
    const speaks = !attach || (startedHere.get() && !spokenFor);
    if (speaks) spokenFor = true;
    setRunning(true);
    setLines([]);
    setNotice(null);
    const result = await runBackup({
      attach,
      onLine: (line) => {
        if (!attach) startedHere.set(); // a refused start sends no line
        if (alive.current) setLines((prev) => [...prev, line]);
      },
    });
    busy.current = false;
    if (speaks) {
      spokenFor = false;
      if (!result.notice?.unknown) startedHere.clear();
    }
    if (!alive.current) {
      // null: the server's result line says neither way (backupRun.js).
      const { tone, text, items = [] } = result.notice || {};
      if (speaks && onScreen.size === 0 && text && tone !== 'ok') {
        const what = /^(the )?backup\b/i.test(text) ? text : `Backup: ${text}`;
        notifyIfGone([what, items.join('; ')].filter(Boolean).join(' '), { kind: tone === 'fail' ? 'error' : 'warning' });
      }
      return;
    }
    setNotice(result.notice);
    setRunning(false);
    if (finished.current) await finished.current(result);
  }, [notifyIfGone]);

  const start = useCallback(async () => {
    if (busy.current) return;
    if (!(await confirm({ title: BACKUP_CONFIRM_TITLE, message: BACKUP_CONFIRM, confirmLabel: 'Run backup' }))) return;
    go(false);
  }, [go, confirm]);

  useEffect(() => {
    alive.current = true;
    getBackupJob().then((job) => {
      if (job && job.status !== 'running' && !spokenFor) startedHere.clear();
      if (alive.current && job?.status === 'running') go(true);
    });
    return () => { alive.current = false; };
  }, [go]);

  return { running, lines, notice, start };
}
