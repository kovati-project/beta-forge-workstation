import { useState } from 'react';
import { Btn } from './Btn';
import { NoAnswerYet } from './NoAnswerYet';
import { Tag } from './Tag';
import { useApp } from '../context/useApp';
import { mergeGpuIndices } from '../utils/gpus';
import './ProfileCard.css';

// The GPUs the loadout names that the host does not have. None while the host's
// GPUs are not known: then nothing can be said to be missing.
const absentGpus = (profile, hostGpus) => (hostGpus.length
  ? (profile.gpus || []).filter((gpu) => !hostGpus.includes(gpu))
  : []);

// One box per GPU of the host, and per GPU the loadout names beyond those.
function MiniGpuDiagram({ profile, hostGpus }) {
  const claimedGpus = profile.gpus || [];
  const absent = absentGpus(profile, hostGpus);
  const gpuList = mergeGpuIndices(hostGpus, claimedGpus);

  // NVLink bridges the profile spans (from /loadouts): A joins GPU0+GPU3, B joins GPU1+GPU2.
  // None with a GPU the host does not have; as above, all while that is not known.
  const bridges = (profile.nvlink_pairs || [])
    .filter((pair) => !hostGpus.length || pair.every((gpu) => hostGpus.includes(gpu)))
    .map((pair) => (pair.includes(0) || pair.includes(3) ? 'Bridge A' : 'Bridge B'));

  return (
    <div className="mini-gpu-diagram">
      <div className="mini-gpu-row">
        {gpuList.map((gpu) => (
          <div
            key={gpu}
            className={`mini-gpu-box ${claimedGpus.includes(gpu) ? 'claimed' : ''} ${absent.includes(gpu) ? 'absent' : ''}`}
            title={absent.includes(gpu) ? `GPU ${gpu} was not found on this host` : undefined}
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
function VramCheck({ profile, gpuMap, hostGpus }) {
  if (!profile.gpus || profile.gpus.length === 0) {
    return (
      <div className="vram-check">
        <span className="vram-check-label">CPU-only loadout</span>
      </div>
    );
  }

  const required = profile.vram_required_gb || 0;

  const absent = absentGpus(profile, hostGpus);
  if (absent.length) {
    return (
      <div className="vram-check unavailable">
        <span className="vram-label">
          ~{required} GiB · {absent.length === 1 ? 'GPU' : 'GPUs'} {absent.join(', ')} not found
        </span>
        <span className="vram-check-icon">✗</span>
      </div>
    );
  }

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

  // Numbers only: what a switch needs is not this figure (api/activation_gates.py),
  // so comparing the two here would reject loadouts that start.
  return (
    <div className="vram-check">
      <span className="vram-label">
        ~{required} GiB · {Math.round(availableVram)} GiB avail
      </span>
    </div>
  );
}

// `canEdit` false: the profile may be out of date, and the editor would save its old values back.
// `busy`: this loadout is the one being switched to. `deleting`: its DELETE is running.
// `asking`: its /activate request has no answer yet.
export function ProfileCard({ profile, isActive, isIncompatible, onActivate, canEdit = true, onEdit, onDelete, switching, busy = false, deleting = false, asking = false }) {
  const { state } = useApp();
  const off = isActive || isIncompatible || switching;
  // Set by its own switch, cleared when focus leaves: the button must keep the focus
  // also once the switch is over and it reads "Active".
  const [held, setHeld] = useState(false);
  if (busy && !held) setHeld(true);
  // Switching to another window also fires blur, but focus stays on the button.
  const handleBlur = (e) => { if (document.activeElement !== e.target) setHeld(false); };

  // Build GPU map from current status. After a failed /status the list is an old
  // reading, so it is left out.
  const gpuMap = {};
  if (state.gpus && !state.statusError) {
    state.gpus.forEach((gpu) => {
      gpuMap[gpu.index] = gpu;
    });
  }

  const handleActivate = () => {
    if (off) {
      return undefined;
    }
    return onActivate(profile.name); // the promise: no second switch meanwhile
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

      <MiniGpuDiagram profile={profile} hostGpus={state.knownGpus} />

      <div className="profile-services">
        {profile.services && profile.services.map((service) => (
          <Tag key={service} variant={profile.accent || 'cyan'}>
            {service}
          </Tag>
        ))}
      </div>

      <VramCheck profile={profile} gpuMap={gpuMap} hostGpus={state.knownGpus} />

      <Btn
        variant={profile.accent || 'cyan'}
        onClick={handleActivate}
        busy={busy}
        disabled={off && !held}
        aria-disabled={(off && held) || undefined}
        onBlur={handleBlur}
      >
        {isActive ? '✓ Active' : 'Activate'}
      </Btn>
      <NoAnswerYet waiting={asking} />

      {profile.custom && (
        <div className="profile-custom-actions">
          <Btn variant="gray" size="sm" disabled={isActive || switching || !canEdit}
               onClick={() => onEdit?.(profile)}>Edit</Btn>
          <Btn variant="gray" size="sm" disabled={isActive || switching} busy={deleting}
               onClick={() => onDelete?.(profile)}>{deleting ? 'Deleting…' : 'Delete'}</Btn>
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
