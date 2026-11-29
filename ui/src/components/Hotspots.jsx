import { GPU_LIMITS } from '../utils/historyChart';
import { VBar } from './VBar';
import { Unavailable } from './Unavailable';
import './Hotspots.css';

const GPU_IDS = [0, 1, 2, 3];
const TOP_CONTAINERS = 5;

function cpuCellColor(pct) {
  if (pct < 20) return 'var(--surface3)';
  if (pct < 50) return 'rgba(0, 217, 255, 0.25)';
  if (pct < 80) return 'rgba(255, 179, 71, 0.6)';
  return 'var(--red)';
}

// Temperature against the alert rules: above 83 is a warning, above 90 critical.
function tempVariant(t) {
  if (t > GPU_LIMITS.tempCrit) return 'red';
  if (t > GPU_LIMITS.tempWarn) return 'amber';
  return 'green';
}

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
      <VBar pct={pct} variant={variant} />
    </div>
  );
}

function GpuRows({ gpu }) {
  const reachable = gpu && GPU_IDS.some((i) => gpu[`GPU${i}`]);
  if (!gpu) return <div className="hs-note">Loading GPU telemetry...</div>;
  if (gpu.available === false || !reachable) {
    return (
      <Unavailable
        what="GPU telemetry"
        reason={reachable ? gpu.error || 'NVML could not be read' : 'Could not reach /api/metrics/gpu'}
      />
    );
  }
  return (
    <div className="hs-gpus">
      {GPU_IDS.map((i) => {
        const g = gpu[`GPU${i}`];
        if (!g || g.temp === null || g.temp === undefined) {
          return (
            <div key={i} className="hs-gpu">
              <div className="hs-gpu-name">GPU {i}</div>
              <div className="hs-note">no reading</div>
            </div>
          );
        }
        const vramPct = g.vram_total_gb ? (g.vram_used_gb / g.vram_total_gb) * 100 : 0;
        return (
          <div key={i} className="hs-gpu">
            <div className="hs-gpu-name">GPU {i}</div>
            <Cell label="Temp" pct={g.temp} variant={tempVariant(g.temp)}>{g.temp}°C</Cell>
            <Cell label="Power" pct={((g.power_w ?? 0) / GPU_LIMITS.powerLimit) * 100} variant="cyan">
              {g.power_w ?? '—'} W
            </Cell>
            <Cell label="Util" pct={g.utilization ?? 0} variant="cyan">{g.utilization ?? '—'}%</Cell>
            <Cell label="VRAM" pct={vramPct} variant={vramVariant(g.vram_used_gb, g.vram_total_gb)}>
              {g.vram_used_gb.toFixed(1)} / {g.vram_total_gb} GB
            </Cell>
          </div>
        );
      })}
      <div className="hs-note">
        Bars: temperature in °C (amber above {GPU_LIMITS.tempWarn}, red above {GPU_LIMITS.tempCrit}),
        power against the {GPU_LIMITS.powerLimit} W limit, util and VRAM in percent (VRAM red under 1 GB free).
      </div>
    </div>
  );
}

function CpuHeatmap({ system }) {
  if (!system) return <div className="hs-note">Loading CPU load...</div>;
  const cores = Array.isArray(system.cpu_cores) ? system.cpu_cores : [];
  if (!cores.length) return <Unavailable what="per-core CPU load" reason="/api/metrics/system returned no per-core data" />;
  return (
    <>
      <div className="hs-heading">CPU cores ({cores.length}){system.cpu_load_pct != null && ` · ${system.cpu_load_pct}% overall`}</div>
      <div className="hs-heatmap">
        {cores.map((pct, i) => (
          <div key={i} className="hs-core" style={{ backgroundColor: cpuCellColor(pct) }} title={`CPU ${i}: ${pct.toFixed(0)}%`} />
        ))}
      </div>
    </>
  );
}

function TopContainers({ containers }) {
  if (!containers) return <div className="hs-note">Loading containers...</div>;
  const top = [...containers]
    .filter((c) => typeof c.memory_mb === 'number')
    .sort((a, b) => b.memory_mb - a.memory_mb)
    .slice(0, TOP_CONTAINERS);
  return (
    <>
      <div className="hs-heading">Top containers by memory</div>
      {top.length === 0 ? (
        <div className="hs-note">No container metrics reported (is cAdvisor running?)</div>
      ) : (
        <div className="hs-containers">
          {top.map((c) => (
            <div key={c.name} className="hs-container">
              <span className="hs-container-name" title={c.name}>{c.name}</span>
              <VBar pct={(c.memory_mb / top[0].memory_mb) * 100} variant="purple" />
              <span className="hs-container-mem">
                {c.memory_mb >= 1024 ? `${(c.memory_mb / 1024).toFixed(1)} GB` : `${Math.round(c.memory_mb)} MB`}
              </span>
            </div>
          ))}
        </div>
      )}
      <div className="hs-note">Per-container CPU is not collected.</div>
    </>
  );
}

export function Hotspots({ gpu, system, containers }) {
  return (
    <div className="hs">
      <div className="hs-col">
        <div className="hs-heading">GPUs against their limits</div>
        <GpuRows gpu={gpu} />
      </div>
      <div className="hs-col">
        <CpuHeatmap system={system} />
        <TopContainers containers={containers} />
      </div>
    </div>
  );
}
