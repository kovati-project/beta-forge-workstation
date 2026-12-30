import { Link } from 'react-router-dom';
import { tabPath } from '../utils/historyChart';
import { mergeGpuIndices, metricsGpuIndices } from '../utils/gpus';
import { ContainerHealthSection } from './ContainerHealthSection';
import './MonitorTiles.css';

function Tile({ title, tone = 'neutral', children }) {
  return (
    <div className={`mt-tile mt-tile-${tone}`}>
      <div className="mt-tile-title">{title}</div>
      {children}
    </div>
  );
}

// `known`: the GPUs /status has listed. They have their tiles before the first
// answer, and keep them when the answer no longer lists one.
function gpuTiles(gpu, known) {
  if (!gpu) {
    const loading = <div className="mt-sub">Loading...</div>;
    if (!known.length) return [<Tile key="gpu" title="GPUs">{loading}</Tile>];
    return known.map((i) => <Tile key={i} title={`GPU ${i}`}>{loading}</Tile>);
  }
  const reported = metricsGpuIndices(gpu);
  const reachable = reported.length > 0;
  if (gpu.available === false || !reachable) {
    return [
      <Tile key="gpu" title="GPUs" tone="warn">
        <div className="mt-big">unavailable</div>
        <div className="mt-sub">{reachable ? gpu.error || 'NVML could not be read' : gpu.failed || '/api/metrics/gpu reported no GPU'}</div>
      </Tile>,
    ];
  }
  return mergeGpuIndices(known, reported).map((i) => {
    const g = gpu[`GPU${i}`];
    if (!g || g.vram_used_gb === null || g.vram_used_gb === undefined) {
      return (
        <Tile key={i} title={`GPU ${i}`} tone="warn">
          <div className="mt-big">no reading</div>
          {(!g || g.error) && <div className="mt-sub">{g ? g.error : 'reported earlier, not now'}</div>}
        </Tile>
      );
    }
    return (
      <Tile key={i} title={`GPU ${i}`} tone={g.active ? 'active' : 'neutral'}>
        <div className="mt-big">{g.utilization ?? '—'}%</div>
        <div className="mt-sub">{doing(g)} · {g.vram_used_gb.toFixed(1)} / {g.vram_total_gb} GiB</div>
      </Tile>
    );
  });
}

// Little memory in use does not say that a card is idle when its load is unknown.
function doing(g) {
  if (g.active) return 'active';
  return typeof g.utilization === 'number' ? 'idle' : 'load unknown';
}

function systemTile(system) {
  if (!system) return <Tile key="sys" title="Host"><div className="mt-sub">Loading...</div></Tile>;
  if (system.cpu_load_pct === undefined && system.ram_used_gb === undefined) {
    return (
      <Tile key="sys" title="Host" tone="warn">
        <div className="mt-big">unavailable</div>
        <div className="mt-sub">{system.failed || '/api/metrics/system reported no figures'}</div>
      </Tile>
    );
  }
  return (
    <Tile key="sys" title="Host">
      <div className="mt-big">{system.cpu_load_pct ?? '—'}% CPU</div>
      <div className="mt-sub">
        RAM {system.ram_used_gb} / {system.ram_total_gb} GiB · disk {system.storage_used_pct ?? '—'}%
      </div>
    </Tile>
  );
}

function containerTile(containers) {
  if (!containers) return <Tile key="ctr" title="Containers"><div className="mt-sub">Loading...</div></Tile>;
  if (containers.available === false) {
    return (
      <Tile key="ctr" title="Containers" tone="warn">
        <div className="mt-big">unavailable</div>
        <div className="mt-sub">{containers.reason || 'Could not reach /api/metrics/containers'}</div>
      </Tile>
    );
  }
  const rows = containers.containers || [];
  // memory_mb is MiB (bytes / 1024**2, api/metrics.py), so / 1024 is GiB.
  const totalGib = rows.reduce((sum, c) => sum + (c.memory_mb || 0), 0) / 1024;
  return (
    <Tile key="ctr" title="Containers" tone={rows.length ? 'neutral' : 'warn'}>
      <div className="mt-big">{rows.length || 'none reported'}</div>
      <div className="mt-sub">{rows.length ? `${totalGib.toFixed(1)} GiB memory in use` : 'is cAdvisor running?'}</div>
    </Tile>
  );
}

function alertTile(alerts) {
  const link = <Link to={tabPath('alerts')} className="mt-link">View alerts</Link>;
  if (!alerts) return <Tile key="alerts" title="Alerts"><div className="mt-sub">Loading...</div></Tile>;
  if (alerts.available === false) {
    return (
      <Tile key="alerts" title="Alerts" tone="warn">
        <div className="mt-big">unknown</div>
        <div className="mt-sub">{alerts.reason || 'alert status could not be read'} · {link}</div>
      </Tile>
    );
  }
  const n = alerts.active.length;
  return (
    <Tile key="alerts" title="Alerts" tone={n ? 'warn' : 'neutral'}>
      <div className="mt-big">{n}</div>
      <div className="mt-sub">active · {link}</div>
    </Tile>
  );
}

export function MonitorTiles({ gpu, system, containers, alerts, knownGpus = [] }) {
  return (
    <div className="mt">
      <div className="mt-tiles">
        {gpuTiles(gpu, knownGpus)}
        {systemTile(system)}
        {containerTile(containers)}
        {alertTile(alerts)}
      </div>
      <div className="mt-health">
        <ContainerHealthSection containers={containers} />
      </div>
    </div>
  );
}
