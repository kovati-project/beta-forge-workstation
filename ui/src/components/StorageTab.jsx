import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { getStorageSummary, getBackupHistory } from '../utils/resourcesAPI';
import { getBackupConfig } from '../utils/settingsAPI';
import { settle, reasonOf } from '../utils/settle';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { VBar } from './VBar';
import { backupState } from '../utils/backupStatus';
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
function CollectionTable({ type, columns, rows, onSelect, error }) {
  if (error) {
    return <Unavailable what={`${TYPE_LABELS[type]} collections`} reason={error} />;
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
                {open && <button type="button" className="row-open" aria-label={`Open ${row.name}`}>›</button>}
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
function ScheduleValue({ config }) {
  if (!config) return <span className="schedule-note">Loading…</span>;
  if (config.unavailable) return <span className="schedule-note">Unavailable: {config.unavailable}</span>;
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

function BackupSection({ backupConfig, backups, historyError, failed, backup }) {
  return (
    <>
      <section className="storage-section">
        <h3>Backup Management</h3>
        <div className="backup-info">
          <div className="backup-row">
            <div className="label">Schedule:</div>
            <div className="value" data-testid="backup-schedule">
              <ScheduleValue config={backupConfig} />
            </div>
          </div>
        </div>
        <Btn
          label={backup.running ? 'Running…' : 'Run Backup Now'}
          onClick={backup.start}
          disabled={backup.running}
          variant="amber"
        />
        <BackupRunOutput running={backup.running} lines={backup.lines} notice={backup.notice} />
      </section>

      <section className="storage-section">
        <h3>Backup History</h3>
        {historyError ? (
          <Unavailable
            key={`${failed.key('load')}:${failed.key('history')}`}
            role={failed.role('history') || failed.role('load')}
            what="backup history"
            reason={historyError}
          />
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

  // On mount and on Refresh (or Retry). What was shown stays on screen while it
  // reloads; a late or superseded answer is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const [summary, history, cfg] = await Promise.all([
      settle(getStorageSummary()), settle(getBackupHistory()), getBackupConfig(),
    ]);
    if (!isCurrent()) return;
    setData(summary.value ?? null);
    setSummaryError(reasonOf(summary));
    setBackups(history.value?.backups ?? []);
    setHistoryError(reasonOf(history));
    setBackupConfig(cfg);
    setLoading(false);
  });

  // 'load': what a Refresh found; 'history': the reload after a backup run.
  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('load');
  };
  // After a run: the history only, so the page does not blank out to "Loading".
  const reloadHistory = async () => {
    const history = await settle(getBackupHistory());
    setBackups(history.value?.backups ?? []);
    setHistoryError(reasonOf(history));
    failed.deliver('history');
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
        retry={Boolean(summaryError || historyError)}
        what="storage"
      />
      {summaryError && (
        <Unavailable key={failed.key('load')} role={failed.role('load')} what="storage summary" reason={summaryError} />
      )}

      {!summaryError && (<>
      <section className="storage-section">
        <h3>Hardware / Partitions</h3>
        {sourceErrors.partitions && (
          <Unavailable what={partitions.length ? 'some partitions' : 'partitions'} reason={sourceErrors.partitions} />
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
        />
      </section>

      </>)}

      <BackupSection
        backupConfig={backupConfig}
        historyError={historyError}
        failed={failed}
        backups={backups}
        backup={backup}
      />
    </div>
  );
}
