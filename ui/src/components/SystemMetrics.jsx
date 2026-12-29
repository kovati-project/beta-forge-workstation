import { useSystemMetrics } from '../hooks/useSystemMetrics';
import { LiveStatus } from './LiveStatus';
import { retryNote } from '../utils/apiErrors';
import './SystemMetrics.css';

function MetricCard({ value, label, color = '--text' }) {
  return (
    <div className="metric-card">
      <div className="metric-card-value" style={{ color: `var(${color})` }}>
        {value}
      </div>
      <div className="metric-card-label">{label}</div>
    </div>
  );
}

export function SystemMetrics() {
  const { metrics, error } = useSystemMetrics();

  // One tree for every state, so the status region is there before its text.
  const frame = (content) => (
    <div className="system-metrics">
      <LiveStatus className="error-state">{error && retryNote(error)}</LiveStatus>
      {content}
    </div>
  );

  if (error) return frame(null);

  if (!metrics) {
    return frame(
      <>
        <div className="skeleton-card"></div>
        <div className="skeleton-card"></div>
        <div className="skeleton-card"></div>
        <div className="skeleton-card"></div>
      </>
    );
  }

  // null is "could not be read" (VRAM without NVML): a dash, never 0.
  const show = (value, format) => (value == null ? '—' : format(value));
  const cpu   = metrics.cpu_load_pct    ?? 0;
  const ram   = metrics.ram_used_gb     ?? 0;
  const ramTotal = metrics.ram_total_gb ?? 1;
  const storagePct = metrics.storage_used_pct ?? 0;

  let cpuColor = '--cyan';
  if (cpu > 90) cpuColor = '--red';
  else if (cpu > 70) cpuColor = '--amber';

  let ramColor = '--text';
  if ((ram / ramTotal) * 100 < 80) ramColor = '--green';

  let storageColor = '--text';
  if (storagePct > 80) storageColor = '--amber';

  return frame(
    <>
      <MetricCard
        value={show(metrics.cpu_load_pct, (v) => `${Math.round(v)}%`)}
        label="CPU Load"
        color={cpuColor}
      />
      <MetricCard
        value={show(metrics.ram_used_gb, (v) => `${Math.round(v)} GiB`)}
        label="RAM"
        color={ramColor}
      />
      <MetricCard
        value={show(metrics.vram_used_gb, (v) => `${Math.round(v)} GiB`)}
        label="VRAM Used"
        color="--cyan"
      />
      <MetricCard
        value={show(metrics.storage_used_tb, (v) => `${v.toFixed(1)} TiB`)}
        label="Data Storage"
        color={storageColor}
      />
    </>
  );
}
