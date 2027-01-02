import React from 'react';
import { Tag } from './Tag';
import { VBar } from './VBar';
import './GpuCard.css';

function GpuCardContent({ gpu, telemetryError, index, announce, bridged }) {
  // The backend answered but could not read NVML. This is not "loading" (skeleton)
  // and not "idle" (zeros): the hardware state is simply unknown.
  if (!gpu && telemetryError) {
    return (
      <div className="gpu-card gpu-card-warning" role={announce ? 'status' : undefined} title={telemetryError}>
        <div className="gpu-card-header">
          <div className="gpu-card-label">
            {index !== undefined ? `GPU ${index}` : 'GPU'}
          </div>
        </div>
        <div style={{ color: 'var(--amber)', fontSize: 'var(--fs-base)', fontWeight: 600 }}>
          Telemetry unavailable
        </div>
        <div
          className="gpu-card-metric-label"
          style={{ textTransform: 'none', wordBreak: 'break-word' }}
        >
          {telemetryError}
        </div>
      </div>
    );
  }

  if (!gpu) {
    return (
      <div className="gpu-card skeleton">
        <div className="skeleton-bar"></div>
        <div className="skeleton-bar"></div>
        <div className="skeleton-bar"></div>
      </div>
    );
  }

  // Determine border color based on temp. 75 and 85 °C are this card view's own
  // early colouring, not hardware limits or the alert rules (83 and 90).
  let borderClass = 'gpu-card-default';
  if (gpu.temp_c > 85) {
    borderClass = 'gpu-card-critical';
  } else if (gpu.temp_c > 75) {
    borderClass = 'gpu-card-warning';
  } else if (gpu.claimed_by_profile) {
    borderClass = 'gpu-card-claimed';
  }

  // Determine temp color
  let tempColor = '--text';
  if (gpu.temp_c > 75) tempColor = '--amber';
  if (gpu.temp_c > 85) tempColor = '--red';
  if (gpu.temp_c !== null && gpu.temp_c < 60) tempColor = '--green';

  // Determine service tag
  let serviceTag = null;
  let serviceVariant = 'gray';
  if (gpu.active_service) {
    serviceTag = gpu.active_service;
    if (gpu.service_type === 'inference') serviceVariant = 'cyan';
    else if (gpu.service_type === 'training') serviceVariant = 'amber';
    else if (gpu.service_type === 'image') serviceVariant = 'purple';
  }

  // VRAM bar variant
  let vramVariant = 'cyan';
  if (gpu.temp_c > 75) vramVariant = 'amber';
  if (gpu.vram_used_gb < 1.0) vramVariant = 'green';

  // Util bar variant
  const utilVariant = gpu.utilization_pct > 20 ? 'cyan' : 'green';

  const vramPct = (gpu.vram_used_gb / gpu.vram_total_gb) * 100;

  return (
    <div className={`gpu-card ${borderClass}`}>
      {bridged && gpu.nvlink_bridge && (
        <div className="gpu-card-bridge-badge">
          {gpu.nvlink_bridge}
        </div>
      )}
      
      <div className="gpu-card-header">
        <div className="gpu-card-label">{`GPU ${gpu.index} · bus ${gpu.bus_id}`}</div>
        {/* Every card here is NVIDIA's: without the prefix the name fits one line. */}
        <div className="gpu-card-name" title={gpu.name || undefined}>
          {gpu.name?.replace(/^NVIDIA /, '') || 'Unknown GPU model'}
        </div>
      </div>

      <div className="gpu-card-metric">
        <div className="gpu-card-metric-label">VRAM</div>
        <VBar pct={vramPct} variant={vramVariant} />
        <div className="gpu-card-metric-value">
          {gpu.vram_used_gb.toFixed(1)} / {gpu.vram_total_gb} GiB
        </div>
      </div>

      <div className="gpu-card-metric">
        <div className="gpu-card-metric-label">Util</div>
        <VBar pct={gpu.utilization_pct ?? 0} variant={utilVariant} />
        <div className="gpu-card-metric-value">{gpu.utilization_pct ?? '—'}%</div>
      </div>

      <div className="gpu-card-metric">
        <div className="gpu-card-metric-label">Temp</div>
        <div className="gpu-card-metric-value" style={{ color: `var(${tempColor})` }}>
          {gpu.temp_c ?? '—'}°C
        </div>
      </div>

      <div className="gpu-card-metric">
        <div className="gpu-card-metric-label">Power</div>
        <div className="gpu-card-metric-value">{gpu.power_w ?? '—'} W</div>
      </div>

      {serviceTag && (
        <div className="gpu-card-service">
          <Tag variant={serviceVariant}>{serviceTag}</Tag>
        </div>
      )}
    </div>
  );
}

// `bridged`: the GPU its nvlink_bridge joins it to is in the host too.
export const GpuCard = React.memo(({ gpu, activeProfile, telemetryError, index, announce, bridged }) => (
  <GpuCardContent
    gpu={gpu}
    activeProfile={activeProfile}
    telemetryError={telemetryError}
    index={index}
    announce={announce}
    bridged={bridged}
  />
));
