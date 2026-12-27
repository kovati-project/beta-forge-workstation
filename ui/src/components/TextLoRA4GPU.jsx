import { Btn } from './Btn';
import { useApp } from '../context/useApp';
import { useLoadouts } from '../hooks/useLoadouts';
import { TRAINING_PROFILES } from '../utils/trainingConfig';
import { bridgedGpus } from '../utils/gpus';
import './TextLoRA4GPU.css';

// What is running now and what that means for training, from /status.
function activeNow({ statusError, gpuTelemetry, activeProfile, runningServices }) {
  // gpuTelemetry is null until the first /status answer.
  if (statusError || !gpuTelemetry) {
    return {
      title: 'Training takes inference offline:',
      detail: 'What is running now could not be read.',
    };
  }
  if (!activeProfile || activeProfile === 'idle') {
    // idle holds no GPU and every loadout can be activated over it.
    return {
      title: activeProfile ? 'The idle loadout is active.' : 'No loadout is active.',
      detail: 'Nothing has to be stopped first.',
    };
  }
  const running = runningServices.length ? runningServices.join(', ') : 'nothing';
  if (activeProfile === TRAINING_PROFILES.text.name) {
    return {
      title: `${activeProfile} is active already (running: ${running}).`,
      detail: 'Stop it before you edit the config, then activate it again for a new run.',
    };
  }
  return {
    title: `Active now: ${activeProfile} (running: ${running}).`,
    detail: 'Stop it before you activate the training loadout. This wizard stops nothing.',
  };
}

export function TextLoRA4GPU({ values, onChange, onNext, onBack }) {
  const { state } = useApp();
  const { profiles } = useLoadouts();
  const { name } = TRAINING_PROFILES.text;
  const loadout = profiles?.find((p) => p.name === name);
  const gpus = loadout?.gpus?.length ? loadout.gpus : TRAINING_PROFILES.text.gpus;
  const bridged = bridgedGpus(state.knownGpus, state.gpuBridges);
  const bridges = [...new Set(state.gpus.filter((g) => gpus.includes(g.index) && bridged.includes(g.index))
    .map((g) => g.nvlink_bridge).filter(Boolean))].sort();
  const now = activeNow(state);

  return (
    <div className="text-lora-gpu">
      <h2 className="gpu-header" tabIndex={-1}>GPU ASSIGNMENT</h2>

      <div className="gpu-info">
        <div className="info-row">
          <span className="info-label">Loadout:</span>
          <span className="info-value">{name}</span>
        </div>
        <div className="info-row">
          <span className="info-label">GPU Configuration:</span>
          <span className="info-value">
            GPU {gpus.join(', ')} · FSDP
            {loadout?.vram_required_gb ? ` · needs ${loadout.vram_required_gb} GiB free VRAM` : ''}
          </span>
        </div>
      </div>

      {/* Mini GPU Diagram */}
      <div className="gpu-diagram">
        {gpus.map((gpu) => (
          <div key={gpu} className="gpu-mini-box">
            {gpu}■
          </div>
        ))}
        {bridges.length > 0 && (
          <div className="bridge-line">
            {bridges.map((bridge) => `${bridge} ━━━━━`).join(' ')}
          </div>
        )}
      </div>

      {/* Warning */}
      <div className="warning-box">
        <span className="warning-icon">⚠</span>
        <div className="warning-text">
          <div className="warning-title">{now.title}</div>
          <div className="warning-services">{now.detail}</div>
        </div>
      </div>

      {/* Acknowledgement */}
      <div className="acknowledge-row">
        <input
          type="checkbox"
          id="ack-checkbox"
          checked={values.interruption_accepted}
          onChange={(e) => onChange({ interruption_accepted: e.target.checked })}
          className="ack-checkbox"
        />
        <label htmlFor="ack-checkbox" className="ack-label">
          I understand active inference will be interrupted
        </label>
      </div>

      <div className="button-row">
        <Btn variant="gray" size="sm" onClick={onBack}>
          ← Back
        </Btn>
        <Btn
          variant="cyan"
          size="sm"
          onClick={onNext}
          disabled={!values.interruption_accepted}
        >
          Next →
        </Btn>
      </div>
    </div>
  );
}
