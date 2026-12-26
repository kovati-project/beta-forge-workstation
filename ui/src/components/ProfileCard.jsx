import { Btn } from './Btn';
import { Tag } from './Tag';
import { useApp } from '../context/useApp';
import './ProfileCard.css';

function MiniGpuDiagram({ profile }) {
  const claimedGpus = profile.gpus || [];
  const gpuList = [0, 1, 2, 3];

  // NVLink bridges the profile spans (from /loadouts): A joins GPU0+GPU3, B joins GPU1+GPU2.
  const bridges = (profile.nvlink_pairs || []).map((pair) =>
    pair.includes(0) || pair.includes(3) ? 'Bridge A' : 'Bridge B');

  return (
    <div className="mini-gpu-diagram">
      <div className="mini-gpu-row">
        {gpuList.map((gpu) => (
          <div
            key={gpu}
            className={`mini-gpu-box ${claimedGpus.includes(gpu) ? 'claimed' : ''}`}
          >
            {gpu}
          </div>
        ))}
      </div>
      {bridges.length > 0 && (
        <div className="mini-bridge-indicator">
          {bridges.join(' + ')}
          {' '}━━━━━
        </div>
      )}
    </div>
  );
}

// `gpuMap` holds the current reading of each GPU; a GPU without one is missing.
function VramCheck({ profile, gpuMap }) {
  if (!profile.gpus || profile.gpus.length === 0) {
    return (
      <div className="vram-check">
        <span className="vram-check-label">CPU-only loadout</span>
      </div>
    );
  }

  const required = profile.vram_required_gb || 0;

  // Not read yet, or not readable now: not "0 GiB avail".
  if (profile.gpus.some((gpuIdx) => !gpuMap[gpuIdx])) {
    return (
      <div className="vram-check">
        <span className="vram-label">~{required} GiB · free VRAM unknown</span>
      </div>
    );
  }

  const availableVram = profile.gpus.reduce(
    (sum, gpuIdx) => sum + gpuMap[gpuIdx].vram_total_gb - gpuMap[gpuIdx].vram_used_gb, 0);
  const hasSpace = availableVram >= required;

  return (
    <div className={`vram-check ${hasSpace ? 'available' : 'unavailable'}`}>
      <span className="vram-label">
        ~{required} GiB · {Math.round(availableVram)} GiB avail
      </span>
      <span className="vram-check-icon">
        {hasSpace ? '✓' : '✗'}
      </span>
    </div>
  );
}

// `canEdit` false: the profile may be out of date, and the editor would save its old values back.
export function ProfileCard({ profile, isActive, isIncompatible, onActivate, canEdit = true, onEdit, onDelete, switching }) {
  const { state } = useApp();

  // Build GPU map from current status. After a failed /status the list is an old
  // reading, so it is left out.
  const gpuMap = {};
  if (state.gpus && !state.statusError) {
    state.gpus.forEach((gpu) => {
      gpuMap[gpu.index] = gpu;
    });
  }

  const handleActivate = () => {
    if (isActive || isIncompatible || switching) {
      return;
    }
    onActivate(profile.name);
  };

  const getAccentColor = () => {
    if (profile.accent === 'amber') return '--amber';
    if (profile.accent === 'purple') return '--purple';
    return '--cyan';
  };

  return (
    <div
      className={`profile-card ${isActive ? 'active' : ''} ${isIncompatible ? 'incompatible' : ''}`}
      style={isActive ? { borderColor: `var(${getAccentColor()})` } : {}}
    >
      {isActive && <div className="profile-badge">ACTIVE</div>}
      {isIncompatible && <div className="profile-badge lock">🔒</div>}

      <div className="profile-header">
        <div className="profile-name">
          {profile.name}
          {profile.custom && <span className="profile-custom-tag">custom</span>}
        </div>
        <div className="profile-description">{profile.description}</div>
      </div>

      <MiniGpuDiagram profile={profile} />

      <div className="profile-services">
        {profile.services && profile.services.map((service) => (
          <Tag key={service} variant={profile.accent || 'cyan'}>
            {service}
          </Tag>
        ))}
      </div>

      <VramCheck profile={profile} gpuMap={gpuMap} />

      <Btn
        variant={profile.accent || 'cyan'}
        onClick={handleActivate}
        disabled={isActive || isIncompatible || switching}
      >
        {isActive ? '✓ Active' : 'Activate'}
      </Btn>

      {profile.custom && (
        <div className="profile-custom-actions">
          <Btn variant="gray" size="sm" disabled={isActive || switching || !canEdit}
               onClick={() => onEdit?.(profile)}>Edit</Btn>
          <Btn variant="gray" size="sm" disabled={isActive || switching}
               onClick={() => onDelete?.(profile)}>Delete</Btn>
        </div>
      )}

      {isIncompatible && (
        <div className="incompatible-tooltip">
          Incompatible with {state.activeProfile} — stop {state.activeProfile} first
        </div>
      )}
    </div>
  );
}
