import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { getStorageSummary, getBackupHistory } from '../utils/resourcesAPI';
import { getBackupConfig } from '../utils/settingsAPI';
import { settle, reasonOf } from '../utils/settle';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { VBar } from './VBar';
import { backupState, FUTURE_NOTE } from '../utils/backupStatus';
import { Btn } from './Btn';
import { StorageDetail } from './StorageDetail';
import { BackupRunOutput } from './BackupRunOutput';
import { useBackupRun } from '../hooks/useBackupRun';
import './StorageTab.css';

const TYPE_LABELS = {
  minio: 'MinIO',
  qdrant: 'Qdrant',
  postgres: 'PostgreSQL',
  filesystem: 'Filesystem',
};

function TypeBadge({ type }) {
  return <span className={`type-badge type-badge--${type}`}>{TYPE_LABELS[type] ?? type}</span>;
}

function PartitionCard({ partition }) {
  const color = partition.percent > 90 ? 'red' : partition.percent > 70 ? 'amber' : 'cyan';
  const device = partition.device.replace('/dev/', '');
  return (
    <div className="partition-card">
      <div className="partition-card__meta">
        <span className="partition-card__device">{device}</span>
        <span className="partition-card__mount">{partition.mountpoint}</span>
        <span className="partition-card__fs">{partition.fstype}</span>
      </div>
      <div className="partition-card__bar">
        <VBar pct={partition.percent} variant={color} />
      </div>
      <div className="partition-card__stats">
        <span><span className="stat-label">Total</span> {partition.total_human}</span>
        <span><span className="stat-label">Used</span> {partition.used_human}</span>
        <span><span className="stat-label">Free</span> {partition.free_human}</span>
      </div>
    </div>
  );
}

// The summary names a source it could not read in `errors` ({source: message})
// and leaves its list empty: that is "could not ask", not "none found".
// `alert` ({ key, role }) is what a Refresh found: see useDeliveredFailure.
function CollectionTable({ type, columns, rows, onSelect, error, alert }) {
  if (error) {
    return <Unavailable key={alert.key} role={alert.role} what={`${TYPE_LABELS[type]} collections`} reason={error} />;
  }
  if (!rows || rows.length === 0) {
    return (
      <div className="collection-empty">No {TYPE_LABELS[type]} collections found</div>
    );
  }
  return (
    <table className="collection-table">
      <thead>
        <tr>
          {columns.map((c) => (
            <th key={c.key}>{c.label}</th>
          ))}
          <th className="col-arrow" />
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          // A directory the API will not list (backups) keeps its size row, with
          // nothing to open.
          const open = row.browsable !== false;
          return (
            <tr
              key={row.name}
              className={open ? 'collection-row' : 'collection-row collection-row--static'}
              onClick={open ? () => onSelect(type, row.name) : undefined}
            >
              {columns.map((c, i) => (
                <td key={c.key}>
                  {c.render ? c.render(row) : (row[c.key] ?? '—')}
                  {/* One item the API could not read: its row says so (the
                      numbers next to it are incomplete). */}
                  {i === 0 && row.error && <div className="row-error">{row.error}</div>}
                </td>
              ))}
              <td className="col-arrow">
                {/* The row is clickable with a mouse; this is the keyboard and
                    screen-reader way in (#286). The row handles the click. */}
                {open && (
                  <button type="button" className="row-open" data-item={`${type}:${row.name}`} aria-label={`Open ${row.name}`}>›</button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// What GET /api/backup/config says about the schedule. The schedule is the host's systemd
// timer (scripts/install-backup-timer.sh); the backend does not store one and refuses to
// change it (PATCH /api/backup/config is 501), so it is shown, never edited, here.
function ScheduleValue({ config, alert }) {
  if (!config) return <span className="schedule-note">Loading…</span>;
  if (config.unavailable) {
    return <span key={alert.key} role={alert.role} className="schedule-note">Unavailable: {config.unavailable}</span>;
  }
  const state = [config.timer, config.timer_enabled].filter(Boolean).join(', ');
  let headline;
  if (config.timer === 'not_installed') headline = <strong>Not installed</strong>;
  else if (config.schedule) headline = <code className="schedule-spec">{config.schedule}</code>;
  else headline = <strong>Unknown</strong>;
  return (
    <>
      {headline}
      {config.schedule && state && <span className="schedule-note"> (timer: {state})</span>}
      {config.schedule_source && <div className="schedule-note">{config.schedule_source}</div>}
    </>
  );
}

function BackupSection({ backupConfig, backups, historyError, historyAlert, loadAlert, backup }) {
  return (
    <>
      <section className="storage-section">
        <h3>Backup Management</h3>
        <div className="backup-info">
          <div className="backup-row">
            <div className="label">Schedule:</div>
            <div className="value" data-testid="backup-schedule">
              <ScheduleValue config={backupConfig} alert={loadAlert} />
            </div>
          </div>
        </div>
        <Btn
          label={backup.running ? 'Running…' : 'Run Backup Now'}
          onClick={backup.start}
          busy={backup.running}
          variant="amber"
        />
        <BackupRunOutput running={backup.running} lines={backup.lines} notice={backup.notice} />
      </section>

      <section className="storage-section">
        <h3>Backup History</h3>
        {historyError ? (
          <Unavailable
            key={historyAlert.key}
            role={historyAlert.role}
            what="backup history"
            reason={historyError}
          />
        ) : backups.length === 0 && backupConfig?.runs_error ? (
          // an older API answers an empty list when the folder cannot be listed
          <Unavailable what="backup history" reason={backupConfig.runs_error} />
        ) : (
        <table className="backups-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Size</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {backups.length === 0 ? (
              <tr>
                <td colSpan="3" className="empty">No backups</td>
              </tr>
            ) : (
              backups.map((backup, idx) => {
                const st = backupState(backup);
                return (
                  <tr key={idx}>
                    <td>{backup.date}</td>
                    <td>{backup.size || '—'}</td>
                    <td className={st.kind === 'success' ? 'success' : st.kind === 'skipped' ? 'skipped' : 'failed'}
                        title={st.title}>
                      {st.icon} {st.label}
                      {backup.future_dated && (
                        <div className="future-note">{backup.future_note || FUTURE_NOTE}</div>
                      )}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
        )}
      </section>
    </>
  );
}

export function StorageTab() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [data, setData] = useState(null);
  const [backups, setBackups] = useState([]);
  const [summaryError, setSummaryError] = useState(null);
  const [historyError, setHistoryError] = useState(null);
  const [backupConfig, setBackupConfig] = useState(null);
  const [loading, setLoading] = useState(true);

  const detailParam = searchParams.get('detail');
  let detailType = null;
  let detailName = null;
  if (detailParam) {
    const sep = detailParam.indexOf(':');
    detailType = detailParam.slice(0, sep);
    detailName = detailParam.slice(sep + 1);
  }

  // Opening an item takes the list off the page, with the pressed button, and going
  // back takes the detail: the keyboard focus goes to the item's name, then back to
  // the button that opens it. Not on page load, nor when the focus is elsewhere.
  const shown = useRef(detailParam);
  useEffect(() => {
    const before = shown.current;
    shown.current = detailParam;
    if (before === detailParam || document.activeElement !== document.body) return;
    const target = detailParam
      ? document.querySelector('.storage-detail .detail-name')
      : [...document.querySelectorAll('.storage-tab .row-open')].find((b) => b.dataset.item === before);
    target?.focus();
  }, [detailParam]);

  // The history is read by a Refresh and, on its own, after a backup run. Each
  // read takes a number; only the answer to the latest one is shown, so a slow
  // Refresh that asked before a run ended cannot put back the history from
  // before that run, nor a run's reload replace a Refresh that asked later.
  const historySeq = useRef(0);
  // Which read the history shown came from, for the alert that goes with it.
  const [historyFrom, setHistoryFrom] = useState('load');

  // On mount and on Refresh (or Retry). What was shown stays on screen while it
  // reloads; a late or superseded answer is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    historySeq.current += 1;
    const asked = historySeq.current;
    const [summary, history, cfg] = await Promise.all([
      settle(getStorageSummary()), settle(getBackupHistory()), getBackupConfig(),
    ]);
    if (!isCurrent()) return;
    setData(summary.value ?? null);
    setSummaryError(reasonOf(summary));
    if (asked === historySeq.current) {
      setBackups(history.value?.backups ?? []);
      setHistoryError(reasonOf(history));
      setHistoryFrom('load');
    }
    setBackupConfig(cfg);
    setLoading(false);
  });

  // What a Refresh found, and what the reload after a backup run found: two,
  // so that neither takes the other's announcement away. Opening an item (or
  // going Back) forgets both, so coming back does not announce them again.
  const loadFailed = useDeliveredFailure(detailParam);
  const historyFailed = useDeliveredFailure(detailParam);
  const reloadAndTell = async () => {
    await reload();
    loadFailed.deliver('load');
  };
  // After a run: the history only, so the page does not blank out to "Loading".
  const reloadHistory = async () => {
    historySeq.current += 1;
    const asked = historySeq.current;
    const history = await settle(getBackupHistory());
    if (asked !== historySeq.current) return; // a Refresh asked since
    setBackups(history.value?.backups ?? []);
    setHistoryError(reasonOf(history));
    setHistoryFrom('history');
    historyFailed.deliver('history');
  };
  const backup = useBackupRun({ onFinished: reloadHistory });

  const handleSelect = (type, name) => {
    setSearchParams({ tab: 'storage', detail: `${type}:${name}` });
  };

  const handleBack = () => {
    setSearchParams({ tab: 'storage' });
  };

  if (detailType && detailName) {
    return (
      <StorageDetail
        key={`${detailType}:${detailName}`}
        type={detailType}
        name={detailName}
        onBack={handleBack}
      />
    );
  }

  if (loading) {
    return <div className="storage-tab"><div className="loading">Loading storage data…</div></div>;
  }

  const collections = data?.collections ?? {};
  const partitions = data?.partitions ?? [];
  const sourceErrors = data?.errors ?? {};
  // What a Refresh found is announced (role="alert"); a new key each time makes
  // a second identical failure a new element, announced again.
  const loadAlert = { key: loadFailed.key('load'), role: loadFailed.role('load') };
  const historyAlert = historyFrom === 'history'
    ? { key: `run-${historyFailed.key('history')}`, role: historyFailed.role('history') }
    : { key: `load-${loadFailed.key('load')}`, role: loadFailed.role('load') };

  const minioColumns = [
    { key: 'name', label: 'Bucket' },
    { key: 'object_count', label: 'Objects' },
    { key: 'size_human', label: 'Size' },
    { key: 'mountpoint', label: 'Mount' },
  ];

  const qdrantColumns = [
    { key: 'name', label: 'Collection' },
    { key: 'points_count', label: 'Points' },
    { key: 'size_human', label: 'Size' },
    { key: 'mountpoint', label: 'Mount' },
  ];

  const postgresColumns = [
    { key: 'name', label: 'Database' },
    { key: 'size_human', label: 'Size' },
    { key: 'mountpoint', label: 'Mount' },
  ];

  const filesystemColumns = [
    { key: 'name', label: 'Directory' },
    { key: 'path', label: 'Path' },
    { key: 'size_human', label: 'Size' },
    { key: 'mountpoint', label: 'Mount' },
  ];

  return (
    <div className="storage-tab">
      <RefreshButton
        row
        onClick={reloadAndTell}
        refreshing={refreshing}
        retry={Boolean(summaryError || historyError || Object.keys(sourceErrors).length || backupConfig?.unavailable)}
        what="storage"
      />
      {summaryError && (
        <Unavailable key={loadAlert.key} role={loadAlert.role} what="storage summary" reason={summaryError} />
      )}

      {!summaryError && (<>
      <section className="storage-section">
        <h3>Hardware / Partitions</h3>
        {sourceErrors.partitions && (
          <Unavailable
            key={loadAlert.key}
            role={loadAlert.role}
            what={partitions.length ? 'some partitions' : 'partitions'}
            reason={sourceErrors.partitions}
          />
        )}
        {partitions.length === 0 ? (
          !sourceErrors.partitions &&
          <div className="collection-empty">No partition data available</div>
        ) : (
          <div className="partitions-list">
            {partitions.map((p) => (
              <PartitionCard key={p.mountpoint} partition={p} />
            ))}
          </div>
        )}
      </section>

      <section className="storage-section">
        <h3>
          <TypeBadge type="minio" /> Buckets
        </h3>
        <CollectionTable
          type="minio"
          columns={minioColumns}
          rows={collections.minio}
          error={sourceErrors.minio}
          onSelect={handleSelect}
          alert={loadAlert}
        />
      </section>

      <section className="storage-section">
        <h3>
          <TypeBadge type="qdrant" /> Collections
        </h3>
        <CollectionTable
          type="qdrant"
          columns={qdrantColumns}
          rows={collections.qdrant}
          error={sourceErrors.qdrant}
          onSelect={handleSelect}
          alert={loadAlert}
        />
      </section>

      <section className="storage-section">
        <h3>
          <TypeBadge type="postgres" /> Databases
        </h3>
        <CollectionTable
          type="postgres"
          columns={postgresColumns}
          rows={collections.postgres}
          error={sourceErrors.postgres}
          onSelect={handleSelect}
          alert={loadAlert}
        />
      </section>

      <section className="storage-section">
        <h3>
          <TypeBadge type="filesystem" /> Directories
        </h3>
        <CollectionTable
          type="filesystem"
          columns={filesystemColumns}
          rows={collections.filesystem}
          error={sourceErrors.filesystem}
          onSelect={handleSelect}
          alert={loadAlert}
        />
      </section>

      </>)}

      <BackupSection
        backupConfig={backupConfig}
        historyError={historyError}
        historyAlert={historyAlert}
        loadAlert={loadAlert}
        backups={backups}
        backup={backup}
      />
    </div>
  );
}
