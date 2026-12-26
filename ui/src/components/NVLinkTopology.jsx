import { useApp } from '../context/useApp';
import { Unavailable } from './Unavailable';
import './NVLinkTopology.css';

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

  // Map GPUs by index for quick access
  const gpuMap = {};
  state.gpus.forEach((gpu) => {
    gpuMap[gpu.index] = gpu;
  });

  // Get GPUs for each row (Bridge pairs)
  const bridgeA = [gpuMap[0], gpuMap[3]]; // GPU 0 and 3
  const bridgeB = [gpuMap[1], gpuMap[2]]; // GPU 1 and 2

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
  const bridgeTone = (bridgeGpus) => {
    const activeGpu = bridgeGpus.find((g) => g && g.vram_used_gb > 1);
    return activeGpu ? toneOf(getServiceType(activeGpu)) : 'idle';
  };

  // What a GPU is doing, in words: the colour alone does not say it (#286).
  const gpuRole = (gpu) => (gpu.vram_used_gb < 5 ? 'idle' : getServiceType(gpu));

  const describeGpu = (gpu) =>
    `GPU ${gpu.index}: ${gpuRole(gpu)}, ${gpu.vram_used_gb.toFixed(1)} of ${gpu.vram_total_gb} GiB, `
    + `${gpu.utilization_pct}% busy, ${gpu.temp_c}°C`;

  const summary = 'NVLink topology. '
    + [...bridgeA, ...bridgeB].filter(Boolean).map(describeGpu).join('; ')
    + '. Bridge A joins GPU 0 and 3, bridge B joins GPU 1 and 2.';

  const isActiveBridge = (bridgeGpus) => {
    return bridgeGpus.some((g) => g && g.vram_used_gb > 1);
  };

  const renderGpuBox = (gpu, x, y) => {
    if (!gpu) return null;

    const vramPct = (gpu.vram_used_gb / gpu.vram_total_gb) * 100;

    return (
      <g key={`gpu-${gpu.index}`} className={`nvl-tone--${gpuTone(gpu)}`}>
        <title>{describeGpu(gpu)}</title>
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

  return (
    <div className="nvlink-topology">
      {/* The sidebar announces a failed /status; this says what the diagram shows. */}
      {state.statusError && (
        <Unavailable what="GPU status refresh" reason={`${state.statusError}. The diagram shows the last reading received.`} />
      )}
      <svg viewBox="0 0 680 160" className="nvlink-svg" role="img" aria-label={summary}>
        {/* Bridge A Row */}
        {renderGpuBox(bridgeA[0], 10, 10)}

        {/* Bridge A Line */}
        <line
          x1="90"
          y1="38"
          x2="270"
          y2="38"
          strokeWidth="2"
          strokeDasharray={isActiveBridge(bridgeA) ? '6,3' : '4,4'}
          className={`bridge-line nvl-tone--${bridgeTone(bridgeA)} ${isActiveBridge(bridgeA) ? 'bridge-active' : 'bridge-idle'}`}
        />

        {/* Bridge A Label */}
        <text
          x="180"
          y="32"
          textAnchor="middle"
          className={`bridge-label nvl-tone--${bridgeTone(bridgeA)}`}
        >
          Bridge A · 56.25 GB/s
        </text>

        {renderGpuBox(bridgeA[1], 270, 10)}

        {/* Bridge B Row */}
        {renderGpuBox(bridgeB[0], 10, 80)}

        {/* Bridge B Line */}
        <line
          x1="90"
          y1="108"
          x2="270"
          y2="108"
          strokeWidth="2"
          strokeDasharray={isActiveBridge(bridgeB) ? '6,3' : '4,4'}
          className={`bridge-line nvl-tone--${bridgeTone(bridgeB)} ${isActiveBridge(bridgeB) ? 'bridge-active' : 'bridge-idle'}`}
        />

        {/* Bridge B Label */}
        <text
          x="180"
          y="102"
          textAnchor="middle"
          className={`bridge-label nvl-tone--${bridgeTone(bridgeB)}`}
        >
          Bridge B · 56.25 GB/s
        </text>

        {renderGpuBox(bridgeB[1], 270, 80)}
      </svg>
    </div>
  );
}
