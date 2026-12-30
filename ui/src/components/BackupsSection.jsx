import { useState, useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import {
  getBackupConfig,
  getBackupHistory,
  deleteBackup,
} from '../utils/settingsAPI';
import {
  backupProblems,
  backupState,
  historyRequest,
  historyView,
  HISTORY_PAGE,
  FUTURE_NOTE,
} from '../utils/backupStatus';
import { settle, reasonOf } from '../utils/settle';
import { errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import { useBackupRun } from '../hooks/useBackupRun';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { BackupRunOutput } from './BackupRunOutput';
import { BusyButton } from './BusyButton';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './Btn.css';
import './BackupsSection.css';

function BackupStatus({ backup, short = false }) {
  const st = backupState(backup);
  const cls = st.kind === 'success' ? 'status-ok' : st.kind === 'skipped' ? 'status-warn' : 'status-fail';
  const label = short && st.kind === 'success' ? 'ok' : st.label;
  return <span className={cls} title={st.title}>{st.icon} {label}</span>;
}

// A run dated in the future (the clock was ahead when it ended): the API does not
// count it as the last backup or for the overdue check, and says so in `future_note`.
function FutureNote({ backup }) {
  return (
    <p className="future-note">
      {backup.future_note || FUTURE_NOTE}
    </p>
  );
}

function SkippedList({ items }) {
  return (
    <ul className="skipped-list">
      {items.map((item) => <li key={item}>{item}</li>)}
    </ul>
  );
}

export function BackupsSection({ isAppliance }) {
  const [config, setConfig] = useState(null);
  // `runs` is the answer that was asked for with `shown` rows on screen
  const [history, setHistory] = useState({ runs: [], shown: HISTORY_PAGE, error: null });
  const [moreError, setMoreError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const { confirm, notifyIfGone } = useDialogs();
  const deleting = useInFlight();
  const paging = useInFlight();

  const wanted = useRef(HISTORY_PAGE);  // rows to show on the next read: "Show more" raises it
  const asked = useRef(0);              // history requests sent
  const answered = useRef(0);           // the newest of them that is on screen
  const rowCount = useRef(0);
  const focusFrom = useRef(null);       // the row to focus once "Show more" has gone
  const moreButton = useRef(null);
  const historyHeading = useRef(null);
  const historyRows = useRef(null);

  const fetchHistory = useCallback(async (shown) => {
    const seq = ++asked.current;
    const hist = await settle(getBackupHistory(historyRequest(shown)));
    return { seq, shown, runs: hist.value?.backups || [], error: reasonOf(hist) };
  }, []);

  // An answer that a later request has overtaken is dropped.
  const showHistory = useCallback(({ seq, shown, runs, error: failure }) => {
    if (seq < answered.current) return;
    answered.current = seq;
    const next = historyView(runs, shown);
    if (!next.hasMore && moreButton.current && document.activeElement === moreButton.current) {
      focusFrom.current = rowCount.current;
    }
    rowCount.current = next.rows.length;
    setHistory({ runs, shown, error: failure });
    setMoreError(null);
  }, []);

  // A failed request is shown as such, not as "No backups yet".
  const loadHistory = useCallback(
    async () => showHistory(await fetchHistory(wanted.current)),
    [fetchHistory, showHistory],
  );

  const failed = useDeliveredFailure(); // the history, read again after an action

  // "Last backup" comes with the config, so it changes with the history. A failed
  // re-read keeps the section as it was and says so.
  const reload = async () => {
    const [cfg] = await Promise.all([getBackupConfig(), loadHistory()]);
    failed.deliver('history');
    if (cfg.unavailable) setError(`Could not refresh the last backup: ${cfg.unavailable}`);
    else setConfig(cfg);
  };

  // A failure here keeps the rows that are on screen.
  const showMore = () => paging.run('more', async () => {
    const before = history.shown;
    wanted.current = before + HISTORY_PAGE;
    const answer = await fetchHistory(wanted.current);
    if (answer.seq < answered.current) return; // a re-read already answered, with as many rows
    if (!answer.error) {
      showHistory(answer);
      return;
    }
    if (answer.seq === asked.current) wanted.current = before; // else a re-read has asked for them too
    setMoreError(answer.error);
    failed.deliver('more');
  });

  // The focused "Show more" button left with the last page: go to the first row it
  // added (the heading if there are no rows) instead of the top of the page.
  useLayoutEffect(() => {
    if (focusFrom.current === null) return;
    const row = Math.min(focusFrom.current, rowCount.current - 1);
    focusFrom.current = null;
    (row < 0 ? historyHeading.current : historyRows.current.rows[row].cells[0]).focus();
  }, [history]);

  // Every Run Backup button (here and on the Storage and Operations pages) is
  // this hook: it asks first, streams the log and keeps the result.
  const backup = useBackupRun({ onFinished: reload });
  const backingUp = backup.running;

  useEffect(() => {
    const loadData = async () => {
      const [cfg] = await Promise.all([getBackupConfig(), loadHistory()]);
      setConfig(cfg);
      setLoading(false);
    };
    loadData();
  }, [loadHistory]);

  const handleRunBackup = backup.start;

  const handleDeleteBackup = async (backup) => {
    if (deleting.isBusy(backup.id)) return;
    if (!(await confirm({
      title: `Delete the backup from ${backup.date || backup.id}?`,
      message: 'This cannot be undone.',
      confirmLabel: 'Delete',
      danger: true,
    }))) return;

    await deleting.run(backup.id, async () => {
      try {
        await deleteBackup(backup.id);
        setError(null);
        await reload();
      } catch (err) {
        const from = `the backup from ${backup.date || backup.id}`;
        setError(errorNotice(`deleting ${from}`, err, 'Failed to delete backup'));
        notifyIfGone(errorNotice(`deleting ${from}`, err, `Failed to delete ${from}`), { kind: noticeKind(err) });
        // No answer: it may be gone. The list says.
        if (noAnswer(err)) await reload();
      }
    });
  };

  if (loading) {
    return <div className="backups-section loading">Loading backup config...</div>;
  }

  if (!config || config.unavailable) {
    return (
      <div className="backups-section">
        <Unavailable what="backup config" reason={config?.unavailable || 'no data returned'} />
      </div>
    );
  }

  const problems = backupProblems(config.health, config.runs_error);
  const { rows, hasMore, heading } = historyView(history.runs, history.shown);

  return (
    <div className="backups-section">
      {error && <div className="error-banner" role="alert">{error}</div>}

      {/* a state found on reading, not the answer to a click: polite, not an alert */}
      <LiveStatus className="backup-problems">
        {problems.length > 0 && problems.map((p) => (
          <p key={p.key}><strong>{p.title}.</strong> {p.text}</p>
        ))}
      </LiveStatus>

      <div className="config-display">
        <div className="config-row">
          <span className="label">Last backup:</span>
          <span className="value">
            {config.last_backup ? (
              <>
                {config.last_backup.date} · {config.last_backup.size} ·{' '}
                <BackupStatus backup={config.last_backup} />
              </>
            ) : (
              config.runs_error ? 'Unknown' : 'Never'
            )}
          </span>
        </div>
        {config.last_backup?.skipped?.length > 0 && (
          <div className="config-row">
            <span className="label">Skipped:</span>
            <SkippedList items={config.last_backup.skipped} />
          </div>
        )}

        <div className="config-row">
          <span className="label">Schedule:</span>
          <div className="schedule-view">
            <code>{config.schedule || 'unknown'}</code>
            {config.timer && config.timer !== 'unknown' && (
              <span className="value"> · timer {config.timer}{config.timer_enabled ? ` (${config.timer_enabled})` : ''}</span>
            )}
            {config.schedule_source && (
              <span className="value"> · {config.schedule_source}</span>
            )}
            <span className="schedule-change">
              To change the time, run this in the repo on the host with the time you want: <code>sudo BACKUP_ONCALENDAR=&apos;*-*-* 03:30:00&apos; bash scripts/install-backup-timer.sh</code>. What the timer backs up (<code>BACKUP_MODE</code>) stays as installed.
            </span>
          </div>
        </div>

        <div className="config-row">
          <span className="label">Destination:</span>
          <span className="value">
            <code>{config.destination}</code>
          </span>
        </div>
      </div>

      {!isAppliance && (
        <BusyButton
          className="run-backup-btn"
          onClick={handleRunBackup}
          busy={backingUp}
        >
          {backingUp ? '⟳ Backup running...' : 'Run Backup Now'}
        </BusyButton>
      )}

      <BackupRunOutput running={backup.running} lines={backup.lines} notice={backup.notice} />

      <div className="history-section">
        <h3 ref={historyHeading} tabIndex={-1}>{heading}</h3>
        <table className="history-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Size</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody ref={historyRows}>
            {history.error ? (
              <tr>
                <td colSpan="4" className="empty">
                  <Unavailable key={failed.key('history')} role={failed.role('history')} what="backup history" reason={history.error} />
                </td>
              </tr>
            ) : rows.length === 0 ? (
              <tr>
                <td colSpan="4" className="empty">
                  {/* an older API answers an empty list when the folder cannot be listed */}
                  {config.runs_error
                    ? <Unavailable what="backup history" reason={config.runs_error} />
                    : 'No backups yet'}
                </td>
              </tr>
            ) : (
              rows.map((backup) => (
                <tr key={backup.id} className={backupState(backup).kind === 'fail' ? 'fail' : ''}>
                  <td className="date" tabIndex={-1}>{backup.date}</td>
                  <td className="size">{backup.size}</td>
                  <td className={`status status-${backupState(backup).kind}`}>
                    <BackupStatus backup={backup} short />
                    {backup.skipped?.length > 0 && <SkippedList items={backup.skipped} />}
                    {backup.future_dated && <FutureNote backup={backup} />}
                  </td>
                  <td className="actions">
                    <BusyButton
                      className="delete-btn"
                      onClick={() => handleDeleteBackup(backup)}
                      busy={deleting.isBusy(backup.id)}
                      aria-label={`Delete backup from ${backup.date || backup.id}`}
                    >
                      {deleting.isBusy(backup.id) ? 'Deleting…' : 'Delete'}
                    </BusyButton>
                    {/* aria-disabled while a run is on, so Retry keeps focus;
                        handleRunBackup then does nothing */}
                    {backup.status === 'fail' && !isAppliance && (
                      <button
                        type="button"
                        className="retry-btn"
                        onClick={handleRunBackup}
                        aria-disabled={backingUp || undefined}
                      >
                        Retry
                      </button>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        {moreError && (
          <Unavailable key={failed.key('more')} role={failed.role('more')} what="older backups" reason={moreError} />
        )}
        {hasMore && (
          // aria-disabled while it loads, so the button keeps focus
          <button
            type="button"
            ref={moreButton}
            className="btn btn-gray btn-sm show-more-btn"
            onClick={showMore}
            aria-disabled={paging.isBusy() || undefined}
          >
            {paging.isBusy() ? 'Loading…' : 'Show more'}
          </button>
        )}
      </div>
    </div>
  );
}
