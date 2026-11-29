import { useState, useEffect } from 'react';
import {
  getBackupConfig,
  getBackupHistory,
  updateBackupSchedule,
  runBackupNow,
  deleteBackup,
} from '../utils/settingsAPI';
import { backupState } from '../utils/backupStatus';
import { Unavailable } from './Unavailable';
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
  const [loading, setLoading] = useState(true);
  const [editingSchedule, setEditingSchedule] = useState(false);
  const [tempSchedule, setTempSchedule] = useState('');
  const [backingUp, setBackingUp] = useState(false);
  const [backupProgress, setBackupProgress] = useState('');
  const [error, setError] = useState(null);

  useEffect(() => {
    const loadData = async () => {
      const cfg = await getBackupConfig();
      const hist = await getBackupHistory();
      setConfig(cfg);
      setHistory(hist.backups || []);
      setTempSchedule(cfg.schedule || '');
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

  const handleRunBackup = async () => {
    if (!window.confirm('Run backup now?')) return;

    setBackingUp(true);
    setBackupProgress('Starting backup...');
    setError(null);

    try {
      const response = await runBackupNow();
      const reader = response.body.getReader();
      const decoder = new TextDecoder();

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value);
        setBackupProgress((prev) => prev + '\n' + chunk);
      }

      // Reload history
      const hist = await getBackupHistory();
      setHistory(hist.backups || []);
    } catch (err) {
      setError(`Backup failed: ${err.message}`);
    } finally {
      setBackingUp(false);
    }
  };

  const handleDeleteBackup = async (backupId) => {
    if (!window.confirm('Delete this backup?')) return;

    try {
      await deleteBackup(backupId);
      const hist = await getBackupHistory();
      setHistory(hist.backups || []);
    } catch (err) {
      setError(`Failed to delete backup: ${err.message}`);
    }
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

  return (
    <div className="backups-section">
      {error && <div className="error-banner">{error}</div>}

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
            {config.destination}{' '}
            <a href="#" className="browse-link">
              [Browse ↗]
            </a>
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

      {backingUp && (
        <div className="backup-progress">
          <pre>{backupProgress}</pre>
        </div>
      )}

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
            {history.length === 0 ? (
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
                      onClick={() => handleDeleteBackup(backup.id)}
                    >
                      Delete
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
