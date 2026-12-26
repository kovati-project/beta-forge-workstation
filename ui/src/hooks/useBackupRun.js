import { useCallback, useEffect, useRef, useState } from 'react';
import { getBackupJob, runBackup } from '../utils/backupRun.js';
import { useDialogs } from './useDialogs.js';

export const BACKUP_CONFIRM_TITLE = 'Run a backup now?';
export const BACKUP_CONFIRM = 'It backs up volumes, service data, databases '
  + 'and configs to the backup destination and can take several minutes.';

// The caller that last followed a run. A page opened while one runs follows it
// too: only the newest one reports, so the result is not said twice.
let newest = null;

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
    newest = alive;
    setRunning(true);
    setLines([]);
    setNotice(null);
    const result = await runBackup({
      attach,
      onLine: (line) => { if (alive.current) setLines((prev) => [...prev, line]); },
    });
    busy.current = false;
    if (!alive.current) {
      // null: the server's result line says neither way (backupRun.js).
      const { tone, text, items = [] } = result.notice || {};
      if (newest === alive && text && tone !== 'ok') {
        notifyIfGone([`Backup: ${text}`, items.join('; ')].filter(Boolean).join(' '), { kind: tone === 'fail' ? 'error' : 'warning' });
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
      if (alive.current && job?.status === 'running') go(true);
    });
    return () => { alive.current = false; };
  }, [go]);

  return { running, lines, notice, start };
}
