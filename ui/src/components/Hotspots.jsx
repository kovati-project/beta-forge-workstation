import { GPU_LIMITS } from '../utils/historyChart';
import { mergeGpuIndices, metricsGpuIndices } from '../utils/gpus';
import { VBar } from './VBar';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import './Hotspots.css';

const TOP_CONTAINERS = 5;

function cpuCellColor(pct) {
  if (pct < 20) return 'var(--surface3)';
  if (pct < 50) return 'var(--cyan-a25)';
  if (pct < 80) return 'var(--amber-a60)';
  return 'var(--red)';
}

// Temperature against the alert rules: above 83 is a warning, above 90 critical.
function tempVariant(t) {
  if (t > GPU_LIMITS.tempCrit) return 'red';
  if (t > GPU_LIMITS.tempWarn) return 'amber';
  return 'green';
}

// A GPU that was read has its memory; a card may still lack a sensor.
const hasReading = (g) => typeof g?.vram_used_gb === 'number';

const powerLimit = (g) => (g.power_limit_w > 0 ? g.power_limit_w : null);

// GPUVRAMCritical fires below 1 GiB free.
function vramVariant(used, total) {
  return total - used < 1 ? 'red' : 'cyan';
}

function Cell({ label, children, pct, variant }) {
  return (
    <div className="hs-cell">
      <div className="hs-cell-top">
        <span className="hs-cell-label">{label}</span>
        <span className="hs-cell-value">{children}</span>
      </div>
      {pct !== null && <VBar pct={pct} variant={variant} />}
    </div>
  );
}

// A GPU's row when there is nothing to chart, saying why.
function EmptyGpuRow({ index, note }) {
  return (
    <div className="hs-gpu">
      <div className="hs-gpu-name">GPU {index}</div>
      <div className="hs-note">{note}</div>
    </div>
  );
}

// `known` as in MonitorTiles: the GPUs /status has listed.
function GpuRows({ gpu, known }) {
  if (!gpu) {
    if (!known.length) return <div className="hs-note">Loading GPU telemetry...</div>;
    return (
      <div className="hs-gpus">
        {known.map((i) => <EmptyGpuRow key={i} index={i} note="Loading..." />)}
      </div>
    );
  }
  const reported = metricsGpuIndices(gpu);
  const reachable = reported.length > 0;
  if (gpu.available === false || !reachable) {
    return (
      <Unavailable
        what="GPU telemetry"
        reason={reachable ? gpu.error || 'NVML could not be read' : gpu.failed || '/api/metrics/gpu reported no GPU'}
      />
    );
  }
  const indices = mergeGpuIndices(known, reported);
  // One figure for the note when every card has the same limit, else each cell says its own.
  const limits = indices.map((i) => gpu[`GPU${i}`])
    .filter(hasReading)
    .map(powerLimit);
  const commonLimit = limits.every((l) => l === limits[0]) ? limits[0] ?? null : null;
  let powerNote = 'no power bar (no power limit reported)';
  if (commonLimit !== null) powerNote = `power against the ${commonLimit} W limit`;
  else if (limits.some((l) => l !== null)) powerNote = "power against each GPU's own limit";
  return (
    <div className="hs-gpus">
      {indices.map((i) => {
        const g = gpu[`GPU${i}`];
        if (!g) return <EmptyGpuRow key={i} index={i} note="no reading: reported earlier, not now" />;
        if (!hasReading(g)) return <EmptyGpuRow key={i} index={i} note={g.error ? `no reading: ${g.error}` : 'no reading'} />;
        const vramPct = g.vram_total_gb ? (g.vram_used_gb / g.vram_total_gb) * 100 : 0;
        const limit = powerLimit(g);
        const powerPct = limit !== null && typeof g.power_w === 'number' ? (g.power_w / limit) * 100 : null;
        return (
          <div key={i} className="hs-gpu">
            <div className="hs-gpu-name">GPU {i}</div>
            <Cell label="Temp" pct={g.temp ?? null} variant={tempVariant(g.temp)}>{g.temp ?? '—'}°C</Cell>
            <Cell label="Power" pct={powerPct} variant="cyan">
              {g.power_w ?? '—'}{commonLimit === null && limit !== null && ` / ${limit}`} W
            </Cell>
            <Cell label="Util" pct={g.utilization ?? null} variant="cyan">{g.utilization ?? '—'}%</Cell>
            <Cell label="VRAM" pct={vramPct} variant={vramVariant(g.vram_used_gb, g.vram_total_gb)}>
              {g.vram_used_gb.toFixed(1)} / {g.vram_total_gb} GiB
            </Cell>
          </div>
        );
      })}
      <div className="hs-note">
        Bars: temperature in °C (amber above {GPU_LIMITS.tempWarn}, red above {GPU_LIMITS.tempCrit}),{' '}
        {powerNote}, util and VRAM in percent (VRAM red under 1 GiB free).
      </div>
    </div>
  );
}

function CpuHeatmap({ system }) {
  if (!system) return <div className="hs-note">Loading CPU load...</div>;
  if (system.failed || Object.keys(system).length === 0) {
    return <Unavailable what="per-core CPU load" reason={system.failed || '/api/metrics/system returned nothing'} />;
  }
  const cores = Array.isArray(system.cpu_cores) ? system.cpu_cores : [];
  if (!cores.length) return <Unavailable what="per-core CPU load" reason="/api/metrics/system returned no per-core data" />;
  const coreLoad = (pct, i) => `CPU ${i}: ${pct.toFixed(0)}%`;
  return (
    <>
      <div className="hs-heading">CPU cores ({cores.length}){system.cpu_load_pct != null && ` · ${system.cpu_load_pct}% overall`}</div>
      {/* Colour, and a title for the pointer. The keyboard, screen readers and
          touch get the figures from the list below: one Tab stop, not one per core. */}
      <div className="hs-heatmap" aria-hidden="true">
        {cores.map((pct, i) => (
          <div key={i} className="hs-core" style={{ backgroundColor: cpuCellColor(pct) }} title={coreLoad(pct, i)} />
        ))}
      </div>
      <details className="hs-core-list">
        <summary>Load per core as a list</summary>
        <ul>
          {cores.map((pct, i) => <li key={i}>{coreLoad(pct, i)}</li>)}
        </ul>
      </details>
    </>
  );
}

function TopList({ heading, rows, valueOf, format, empty }) {
  const top = rows
    .filter((c) => typeof valueOf(c) === 'number')
    .sort((x, y) => valueOf(y) - valueOf(x))
    .slice(0, TOP_CONTAINERS);
  const max = top.length ? valueOf(top[0]) : 0;
  return (
    <>
      <div className="hs-heading">{heading}</div>
      {top.length === 0 ? (
        <div className="hs-note">{empty}</div>
      ) : (
        <div className="hs-containers">
          {top.map((c) => (
            <div key={c.name} className="hs-container">
              <span className="hs-container-name">{c.name}</span>
              <VBar pct={max > 0 ? (valueOf(c) / max) * 100 : 0} variant="purple" />
              <span className="hs-container-mem">{format(valueOf(c))}</span>
            </div>
          ))}
        </div>
      )}
    </>
  );
}

// memory_mb is MiB (bytes / 1024**2, api/metrics.py).
const formatMemory = (mib) => (mib >= 1024 ? `${(mib / 1024).toFixed(1)} GiB` : `${Math.round(mib)} MiB`);

function TopContainers({ containers }) {
  const down = containers?.available === false;
  const seen = useSeen(containers && !down);
  if (!containers) return <div className="hs-note">Loading containers...</div>;
  const notice = down && (
    <>
      <div className="hs-heading">Top containers</div>
      <Unavailable what="container metrics" reason={containers.reason} />
    </>
  );
  const rows = containers.containers || [];
  return (
    <>
      {/* cAdvisor can go away while the backend is fine: nothing else says so. */}
      <LiveStatus>{seen && notice}</LiveStatus>
      {down ? !seen && notice : (
        <>
          <TopList
            heading="Top containers by memory"
            rows={[...rows]}
            valueOf={(c) => c.memory_mb}
            format={formatMemory}
            empty="No container metrics reported (is cAdvisor running?)"
          />
          <TopList
            heading="Top containers by CPU (% of one core)"
            rows={[...rows]}
            valueOf={(c) => c.cpu_percent}
            format={(v) => `${v.toFixed(1)}%`}
            empty="CPU not reported"
          />
        </>
      )}
    </>
  );
}

export function Hotspots({ gpu, system, containers, knownGpus = [] }) {
  return (
    <div className="hs">
      <div className="hs-col">
        <div className="hs-heading">GPUs against their limits</div>
        <GpuRows gpu={gpu} known={knownGpus} />
      </div>
      <div className="hs-col">
        <CpuHeatmap system={system} />
        <TopContainers containers={containers} />
      </div>
    </div>
  );
}
