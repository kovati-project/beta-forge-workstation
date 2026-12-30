import { useApp } from '../context/useApp';
import { Unavailable } from './Unavailable';
import { switchPhaseText } from '../utils/switchPhase';
import './SwitchingBanner.css';
import { asSentence } from '../utils/apiErrors';

export function SwitchingBanner() {
  const { state } = useApp();

  if (!state.switching) {
    return null;
  }

  return (
    <div className="switching-banner">
      <div className="switching-banner-content">
        <div className="switching-header">
          <span className="switching-icon">⟳</span>
          <span className="switching-text">
            {/* active_profile is still the old profile until the switch
                finishes, so only name a target this UI actually requested. */}
            {state.switchTarget ? `SWITCHING TO ${state.switchTarget.name}` : 'SWITCHING LOADOUT'}
          </span>
        </div>

        {state.statusError && (
          <Unavailable what="switch progress" reason={`${asSentence(state.statusError)} This is the last status received.`} />
        )}

        <div className="switching-progress">
          <div className="switching-progress-bar">
            <div className="switching-progress-fill"></div>
          </div>
          <div className="switching-phase">{switchPhaseText(state.phase, { loadoutRunning: Boolean(state.activeProfile) })}</div>
        </div>

        {/* Nothing is stopped while images download, so no VRAM is draining yet. */}
        {state.phase !== 'pulling' && (
          <div className="switching-note">
            GPU VRAM draining — do not power off
          </div>
        )}
      </div>
    </div>
  );
}
