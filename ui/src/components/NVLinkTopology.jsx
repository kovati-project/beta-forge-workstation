import { Fragment } from 'react';
import { useApp } from '../context/useApp';
import { Unavailable } from './Unavailable';
import './NVLinkTopology.css';

// The drawing as rows of GPU indices: first one per bridge (two known GPUs with
// the same label, in label order), then the other GPUs two per row without one.
// The labels come from the profiles file, so one of them may name a bridge whose
// other GPU the host does not have: that draws nothing.
function toRows(known, labels) {
  const rows = [...new Set(known.map((i) => labels[i]).filter(Boolean))].sort()
    .map((bridge) => ({ bridge, gpus: known.filter((i) => labels[i] === bridge) }))
    .filter((row) => row.gpus.length === 2);
  const bridged = rows.flatMap((row) => row.gpus);
  const rest = known.filter((i) => !bridged.includes(i));
  for (let i = 0; i < rest.length; i += 2) rows.push({ bridge: null, gpus: rest.slice(i, i + 2) });
  return rows;
}

const ROW_HEIGHT = 70;

export function NVLinkTopology() {
  const { state } = useApp();

  if (!state.gpus || state.gpus.length === 0) {
    // NVML unreadable, or /status failed before it ever answered: say so rather
    // than show a loading skeleton forever.
    const failure = !state.gpuTelemetry && state.statusError;
    if (failure || state.gpuTelemetry?.available === false) {
      return (
        // A failed /status is announced by the sidebar.
        <div className="nvlink-topology nvlink-topology-unavailable" role={failure ? undefined : 'status'}>
          <div className="nvlink-unavailable-title">GPU telemetry unavailable</div>
          <div className="nvlink-unavailable-error">
            {failure ? `GET /status failed: ${state.statusError}` : (state.gpuTelemetry.error || 'NVML could not be read')}
          </div>
        </div>
      );
    }
    return (
      <div className="nvlink-topology skeleton">
        <div className="skeleton-bar" style={{ width: '100%', height: '160px' }}></div>
      </div>
    );
  }

  const gpuMap = {};
  state.gpus.forEach((gpu) => {
    gpuMap[gpu.index] = gpu;
  });
  // Every GPU reported since the page was loaded: one without a current reading
  // keeps its box and its bridge.
  const rows = toRows(state.knownGpus, state.gpuBridges);

  const getServiceType = (gpu) => {
    if (!gpu || gpu.vram_used_gb < 1) return null;
    return gpu.service_type || 'inference'; // Default to inference
  };

  // Colour by what the GPU does: the tones are classes in NVLinkTopology.css,
  // so the diagram uses the design tokens (#354).
  const toneOf = (serviceType) => {
    if (serviceType === 'training' || serviceType === 'image') return serviceType;
    return serviceType ? 'inference' : 'idle';
  };
  const gpuTone = (gpu) => (!gpu || gpu.vram_used_gb < 5 ? 'idle' : toneOf(getServiceType(gpu)));
  // What a GPU is doing, in words: the colour alone does not say it (#286).
  const gpuRole = (gpu) => (gpu.vram_used_gb < 5 ? 'idle' : getServiceType(gpu));

  const describeGpu = (index) => {
    const gpu = gpuMap[index];
    if (!gpu) return `GPU ${index}: no reading, reported earlier, not now`;
    return `GPU ${index}: ${gpuRole(gpu)}, ${gpu.vram_used_gb.toFixed(1)} of ${gpu.vram_total_gb} GiB, `
      + `${gpu.utilization_pct}% busy, ${gpu.temp_c}°C`;
  };

  const joins = rows.filter((row) => row.bridge)
    .map(({ bridge, gpus: [a, b] }) => `${bridge} joins GPU ${a} and ${b}`);
  const summary = 'NVLink topology. '
    + rows.flatMap((row) => row.gpus).map(describeGpu).join('; ')
    + (joins.length ? `. ${joins.join(', ')}.` : '.');

  const renderGpuBox = (index, x, y) => {
    const gpu = gpuMap[index];
    if (!gpu) {
      return (
        <g key={`gpu-${index}`} className="nvl-tone--idle">
          <title>{describeGpu(index)}</title>
          <rect x={x} y={y} width="80" height="56" strokeWidth="1" rx="3" className="gpu-box" />
          <text x={x + 40} y={y + 14} textAnchor="middle" className="gpu-label">GPU {index}</text>
          {/* One line is wider than the box. */}
          {['reported', 'earlier,', 'not now'].map((words, i) => (
            <text key={words} x={x + 40} y={y + 27 + i * 11} textAnchor="middle" className="gpu-util">
              {words}
            </text>
          ))}
          <text x={x + 84} y={y + 54} className="gpu-role">no reading</text>
        </g>
      );
    }

    const vramPct = (gpu.vram_used_gb / gpu.vram_total_gb) * 100;

    return (
      <g key={`gpu-${gpu.index}`} className={`nvl-tone--${gpuTone(gpu)}`}>
        <title>{describeGpu(index)}</title>
        {/* GPU Box */}
        <rect
          x={x}
          y={y}
          width="80"
          height="56"
          strokeWidth="1"
          rx="3"
          className="gpu-box"
        />

        {/* VRAM Fill Bar */}
        <rect
          x={x}
          y={y + 50}
          width={(vramPct / 100) * 80}
          height="6"
          rx="1"
          className="gpu-vram-bar"
        />

        {/* GPU Label */}
        <text
          x={x + 40}
          y={y + 14}
          textAnchor="middle"
          className="gpu-label"
        >
          GPU {gpu.index}
        </text>

        {/* VRAM Text */}
        <text
          x={x + 40}
          y={y + 28}
          textAnchor="middle"
          className="gpu-vram"
        >
          {gpu.vram_used_gb.toFixed(1)}/{gpu.vram_total_gb}GiB
        </text>

        {/* Util + Temp */}
        <text
          x={x + 40}
          y={y + 40}
          textAnchor="middle"
          className="gpu-util"
        >
          {gpu.utilization_pct}% · {gpu.temp_c}°C
        </text>

        {/* Role in words, beside the box */}
        <text
          x={x + 84}
          y={y + 54}
          className="gpu-role"
        >
          {gpuRole(gpu)}
        </text>
      </g>
    );
  };

  const renderRow = ({ bridge, gpus: [left, right] }, row) => {
    const y = 10 + row * ROW_HEIGHT;
    // In use only with a reading from both ends: otherwise nobody can say so.
    const ends = [gpuMap[left], gpuMap[right]];
    const activeGpu = ends.every(Boolean) ? ends.find((g) => g.vram_used_gb > 1) : undefined;
    const tone = activeGpu ? toneOf(getServiceType(activeGpu)) : 'idle';

    return (
      <Fragment key={left}>
        {renderGpuBox(left, 10, y)}
        {bridge && (
          <>
            <line
              x1="90"
              y1={y + 28}
              x2="270"
              y2={y + 28}
              strokeWidth="2"
              strokeDasharray={activeGpu ? '6,3' : '4,4'}
              className={`bridge-line nvl-tone--${tone} ${activeGpu ? 'bridge-active' : 'bridge-idle'}`}
            />
            <text x="180" y={y + 22} textAnchor="middle" className={`bridge-label nvl-tone--${tone}`}>
              {bridge}
            </text>
          </>
        )}
        {right !== undefined && renderGpuBox(right, 270, y)}
      </Fragment>
    );
  };

  return (
    <div className="nvlink-topology">
      {/* The sidebar announces a failed /status; this says what the diagram shows. */}
      {state.statusError && (
        <Unavailable what="GPU status refresh" reason={`${state.statusError}. The diagram shows the last reading received.`} />
      )}
      <svg viewBox={`0 0 680 ${20 + rows.length * ROW_HEIGHT}`} className="nvlink-svg" role="img" aria-label={summary}>
        {rows.map(renderRow)}
      </svg>
    </div>
  );
}
