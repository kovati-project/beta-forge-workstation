import { useState, useEffect } from 'react';
import {
  getBackupConfig,
  getBackupHistory,
  updateBackupSchedule,
  deleteBackup,
} from '../utils/settingsAPI';
import { backupProblems, backupState } from '../utils/backupStatus';
import { settle, reasonOf } from '../utils/settle';
import { useBackupRun } from '../hooks/useBackupRun';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { BackupRunOutput } from './BackupRunOutput';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './BackupsSection.css';

function BackupStatus({ backup, short = false }) {
  const st = backupState(backup);
  const cls = st.kind === 'success' ? 'status-ok' : st.kind === 'skipped' ? 'status-warn' : 'status-fail';
  const label = short && st.kind === 'success' ? 'ok' : st.label;
  return <span className={cls} title={st.title}>{st.icon} {label}</span>;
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
  const [history, setHistory] = useState([]);
  const [historyError, setHistoryError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [editingSchedule, setEditingSchedule] = useState(false);
  const [tempSchedule, setTempSchedule] = useState('');
  const [error, setError] = useState(null);
  const { confirm } = useDialogs();
  const deleting = useInFlight();

  // A failed request is shown as such, not as "No backups yet".
  const loadHistory = async () => {
    const hist = await settle(getBackupHistory());
    setHistory(hist.value?.backups || []);
    setHistoryError(reasonOf(hist));
  };

  const failed = useDeliveredFailure(); // the history, read again after an action

  // "Last backup" comes with the config, so it changes with the history. A failed
  // re-read keeps the section as it was and says so.
  const reload = async () => {
    const [cfg] = await Promise.all([getBackupConfig(), loadHistory()]);
    failed.deliver('history');
    if (cfg.unavailable) setError(`Could not refresh the last backup: ${cfg.unavailable}`);
    else setConfig(cfg);
  };

  // Every Run Backup button (here and on the Storage and Operations pages) is
  // this hook: it asks first, streams the log and keeps the result.
  const backup = useBackupRun({ onFinished: reload });
  const backingUp = backup.running;

  useEffect(() => {
    const loadData = async () => {
      const [cfg] = await Promise.all([getBackupConfig(), loadHistory()]);
      setConfig(cfg);
      setTempSchedule(cfg?.schedule || '');
      setLoading(false);
    };
    loadData();
  }, []);

  const handleEditSchedule = () => {
    setEditingSchedule(true);
  };

  const handleSaveSchedule = async () => {
    try {
      await updateBackupSchedule(tempSchedule);
      setConfig((prev) => ({ ...prev, schedule: tempSchedule }));
      setEditingSchedule(false);
      setError(null);
    } catch (err) {
      setError(`Failed to update schedule: ${err.message}`);
    }
  };

  const handleCancelSchedule = () => {
    setEditingSchedule(false);
  };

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
        setError(`Failed to delete backup: ${err.message}`);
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

  const problems = backupProblems(config.health);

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
              'Never'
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
          {editingSchedule ? (
            <div className="schedule-edit">
              <input
                type="text"
                aria-label="Backup schedule (cron expression)"
                value={tempSchedule}
                onChange={(e) => setTempSchedule(e.target.value)}
                className="schedule-input"
                placeholder="0 6 * * *"
              />
              <button className="save-btn" onClick={handleSaveSchedule}>
                Save
              </button>
              <button className="cancel-btn" onClick={handleCancelSchedule}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="schedule-view">
              <code>{config.schedule || 'unknown'}</code>
              {config.timer && config.timer !== 'unknown' && (
                <span className="value"> · timer {config.timer}{config.timer_enabled ? ` (${config.timer_enabled})` : ''}</span>
              )}
              {config.schedule_source && (
                <span className="value"> · {config.schedule_source}</span>
              )}
              {!isAppliance && config.schedule_editable !== false && (
                <button className="edit-btn" onClick={handleEditSchedule}>
                  Edit Schedule
                </button>
              )}
            </div>
          )}
        </div>

        <div className="config-row">
          <span className="label">Destination:</span>
          <span className="value">
            <code>{config.destination}</code>
          </span>
        </div>
      </div>

      {!isAppliance && (
        <button
          className="run-backup-btn"
          onClick={handleRunBackup}
          disabled={backingUp}
        >
          {backingUp ? '⟳ Backup running...' : 'Run Backup Now'}
        </button>
      )}

      <BackupRunOutput running={backup.running} lines={backup.lines} notice={backup.notice} />

      <div className="history-section">
        <h3>History (Last 10)</h3>
        <table className="history-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Size</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {historyError ? (
              <tr>
                <td colSpan="4" className="empty">
                  <Unavailable key={failed.key('history')} role={failed.role('history')} what="backup history" reason={historyError} />
                </td>
              </tr>
            ) : history.length === 0 ? (
              <tr>
                <td colSpan="4" className="empty">
                  No backups yet
                </td>
              </tr>
            ) : (
              history.map((backup) => (
                <tr key={backup.id} className={backupState(backup).kind === 'fail' ? 'fail' : ''}>
                  <td className="date">{backup.date}</td>
                  <td className="size">{backup.size}</td>
                  <td className={`status status-${backupState(backup).kind}`}>
                    <BackupStatus backup={backup} short />
                    {backup.skipped?.length > 0 && <SkippedList items={backup.skipped} />}
                  </td>
                  <td className="actions">
                    <button
                      className="delete-btn"
                      onClick={() => handleDeleteBackup(backup)}
                      disabled={deleting.isBusy(backup.id)}
                      aria-label={`Delete backup from ${backup.date || backup.id}`}
                    >
                      {deleting.isBusy(backup.id) ? 'Deleting…' : 'Delete'}
                    </button>
                    {backup.status === 'fail' && !isAppliance && (
                      <button className="retry-btn" onClick={handleRunBackup} disabled={backingUp}>
                        Retry
                      </button>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
