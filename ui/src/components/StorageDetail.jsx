import { useState } from 'react';
import { getStorageDetail } from '../utils/resourcesAPI';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { VBar } from './VBar';
import './StorageDetail.css';

const TYPE_LABELS = {
  minio: 'MinIO',
  qdrant: 'Qdrant',
  postgres: 'PostgreSQL',
  filesystem: 'Filesystem',
};

// The heading of the info card, in the words of the lists on the Storage tab.
const INFO_HEADINGS = {
  minio: 'Bucket Info',
  qdrant: 'Collection Info',
  postgres: 'Database Info',
  filesystem: 'Directory Info',
};

function HardwareCard({ hardware }) {
  if (!hardware) return null;
  const color = hardware.percent > 90 ? 'red' : hardware.percent > 70 ? 'amber' : 'cyan';
  const device = hardware.device?.replace('/dev/', '') || '—';
  return (
    <div className="detail-hardware-card">
      <div className="detail-hardware-card__header">Hardware</div>
      <div className="detail-hardware-card__grid">
        <div className="hw-field">
          <span className="hw-label">Device</span>
          <span className="hw-value hw-value--mono">{device}</span>
        </div>
        <div className="hw-field">
          <span className="hw-label">Mount</span>
          <span className="hw-value hw-value--mono hw-value--cyan">{hardware.mountpoint}</span>
        </div>
        <div className="hw-field">
          <span className="hw-label">Filesystem</span>
          <span className="hw-value">{hardware.fstype}</span>
        </div>
        <div className="hw-field">
          <span className="hw-label">Total</span>
          <span className="hw-value">{hardware.total_human}</span>
        </div>
        <div className="hw-field">
          <span className="hw-label">Used</span>
          <span className="hw-value">{hardware.used_human}</span>
        </div>
        <div className="hw-field">
          <span className="hw-label">Free</span>
          <span className="hw-value hw-value--free">{hardware.free_human}</span>
        </div>
      </div>
      {hardware.percent > 0 && (
        <div className="detail-hardware-card__bar">
          <VBar pct={hardware.percent} variant={color} />
        </div>
      )}
    </div>
  );
}

function MetaCard({ type, meta }) {
  if (!meta) return null;

  const rows = [];

  if (type === 'minio') {
    rows.push(['Objects', meta.object_count ?? '—']);
    rows.push(['Total size', meta.total_size_human ?? '—']);
  }

  if (type === 'qdrant') {
    rows.push(['Status', meta.status ?? '—']);
    rows.push(['Points', meta.points_count?.toLocaleString() ?? '—']);
    rows.push(['Segments', meta.segments_count ?? '—']);
    if (meta.vectors_config) {
      const cfg = meta.vectors_config;
      const size = typeof cfg === 'object' && cfg.size ? cfg.size : '—';
      const dist = typeof cfg === 'object' && cfg.distance ? cfg.distance : (meta.distance ?? '—');
      rows.push(['Vector size', size]);
      rows.push(['Distance', dist]);
    }
    if (meta.on_disk_payload !== null && meta.on_disk_payload !== undefined) {
      rows.push(['On-disk payload', meta.on_disk_payload ? 'Yes' : 'No']);
    }
  }

  if (type === 'postgres') {
    rows.push(['Tables', meta.table_count ?? '—']);
  }

  if (type === 'filesystem') {
    rows.push(['Path', meta.path ?? '—']);
    rows.push(['Items', meta.item_count ?? '—']);
  }

  if (rows.length === 0) return null;

  return (
    <div className="detail-meta-card">
      <div className="detail-meta-card__header">{INFO_HEADINGS[type]}</div>
      <table className="detail-meta-table">
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <td className="meta-label">{label}</td>
              <td className="meta-value">{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ItemsTable({ type, items }) {
  if (!items || items.length === 0) {
    return (
      <div className="detail-empty">
        {type === 'qdrant' ? 'No item listing available for vector collections.' : 'No items found.'}
      </div>
    );
  }

  const columns = {
    minio: [
      { key: 'name', label: 'Object' },
      { key: 'size_human', label: 'Size' },
      { key: 'last_modified', label: 'Modified', render: (r) => r.last_modified ? new Date(r.last_modified).toLocaleDateString() : '—' },
    ],
    postgres: [
      { key: 'name', label: 'Table' },
      { key: 'size_human', label: 'Size' },
    ],
    filesystem: [
      { key: 'name', label: 'Name', render: (r) => <span className={r.is_dir ? 'item-dir' : ''}>{r.is_dir ? '📁 ' : ''}{r.name}</span> },
      { key: 'size_human', label: 'Size' },
      { key: 'modified', label: 'Modified', render: (r) => r.modified ? new Date(r.modified).toLocaleDateString() : '—' },
    ],
  }[type] ?? [{ key: 'name', label: 'Name' }];

  return (
    <table className="detail-items-table">
      <thead>
        <tr>
          {columns.map((c) => <th key={c.key}>{c.label}</th>)}
        </tr>
      </thead>
      <tbody>
        {items.map((item, idx) => (
          <tr key={idx}>
            {columns.map((c, i) => (
              <td key={c.key}>
                {c.render ? c.render(item) : (item[c.key] ?? '—')}
                {/* A directory whose size could not be read in full. */}
                {i === 0 && item.error && <div className="row-error">{item.error}</div>}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function StorageDetail({ type, name, onBack }) {
  // StorageTab keys this by item, so another item is a new mount: an answer for
  // the item left behind is dropped with it (#288), as is one superseded by a
  // newer load (#287). The detail shown stays on screen while a Refresh runs,
  // and after one that fails, next to the error.
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [errorKey, setErrorKey] = useState(0); // a new element for each failure, announced again

  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    try {
      const d = await getStorageDetail(type, name);
      if (!isCurrent()) return;
      setDetail(d);
      setError(null);
    } catch (e) {
      if (!isCurrent()) return;
      setError(e.message);
      setErrorKey((n) => n + 1);
    } finally {
      if (isCurrent()) setLoading(false);
    }
  });

  return (
    <div className="storage-detail">
      <div className="detail-nav">
        <button className="detail-back" onClick={onBack}>
          ← Storage
        </button>
        <div className="detail-title">
          <span className={`type-badge type-badge--${type}`}>{TYPE_LABELS[type] ?? type}</span>
          {/* Takes the focus when the item is opened (StorageTab). */}
          <h2 className="detail-name" tabIndex={-1}>{name}</h2>
        </div>
        {!loading && (
          <span className="detail-refresh">
            <RefreshButton onClick={reload} refreshing={refreshing} retry={Boolean(error)} what={`${TYPE_LABELS[type] ?? type} ${name}`} />
          </span>
        )}
      </div>

      {loading && <div className="detail-loading">Loading…</div>}

      {error && <div key={errorKey} role="alert" className="detail-error">{error}</div>}

      {!loading && detail && (
        <div className="detail-body">
          <div className="detail-cards-row">
            <HardwareCard hardware={detail.hardware} />
            <MetaCard type={type} meta={detail.meta} />
          </div>

          <div className="detail-section">
            <div className="detail-section__header">
              {type === 'qdrant' ? 'Vector Collection Details' : 'Contents'}
            </div>
            {/* The API sends only the largest objects of a large bucket. */}
            {type === 'minio' && detail.meta?.object_count > detail.items?.length && (
              <p className="detail-limit">
                Showing the largest {detail.items.length.toLocaleString()} of{' '}
                {detail.meta.object_count.toLocaleString()} objects.
              </p>
            )}
            <ItemsTable type={type} items={detail.items} />
          </div>
        </div>
      )}
    </div>
  );
}
