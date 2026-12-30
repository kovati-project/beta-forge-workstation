import { Btn } from './Btn';
import { FieldProblem } from './FieldProblem';
import { useApp } from '../context/useApp';
import { BASE_MODELS_TEXT, TRAINING_PROFILES, VRAM_ESTIMATES } from '../utils/trainingConfig';
import { unreadableGpus } from '../utils/gpus';
import './TextLoRA2BaseModel.css';

// The memory of the GPUs the training loadout takes, as /status reports it:
// { total, indexes } or { reason } when there is no reading. Total, not free:
// whatever runs now is stopped before training.
function useTrainingGpuMemory() {
  const { state } = useApp();
  if (state.statusError || state.gpuTelemetry?.available === false) {
    return { reason: 'GPU status could not be read' };
  }
  // The memory of the others would be too low a total, and block a model that fits.
  const unread = Object.keys(unreadableGpus(state.gpuTelemetry)).map(Number)
    .filter((i) => TRAINING_PROFILES.text.gpus.includes(i));
  if (unread.length) return { reason: `GPU ${unread.join(', ')} cannot be read` };
  const gpus = state.gpus.filter((g) => TRAINING_PROFILES.text.gpus.includes(g.index) && g.vram_total_gb > 0);
  if (!gpus.length) {
    return { reason: state.gpuTelemetry ? 'this host reports none of these GPUs' : 'GPU status not read yet' };
  }
  return {
    total: Math.round(gpus.reduce((sum, g) => sum + g.vram_total_gb, 0)),
    indexes: gpus.map((g) => g.index),
  };
}

export function TextLoRA2BaseModel({ values, onChange, onNext, onBack }) {
  const selected = values.base_model;
  const vramRequired = VRAM_ESTIMATES[selected];
  const memory = useTrainingGpuMemory();
  // Without a reading nothing is known against the model, so it does not block.
  const fits = memory.total === undefined || vramRequired <= memory.total;
  const problem = fits ? null
    : `The estimate for this model is above the ${memory.total} GiB these GPUs have. Choose a smaller model.`;

  return (
    <div className="text-lora-base-model">
      <h2 className="model-header" tabIndex={-1}>BASE MODEL</h2>

      <div className="model-select-wrapper">
        <select
          className="model-select"
          aria-label="Base model"
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? 'text-lora-model-problem' : undefined}
          value={selected}
          onChange={(e) => onChange({ base_model: e.target.value })}
        >
          {BASE_MODELS_TEXT.map((model) => (
            <option key={model.id} value={model.id}>
              {model.label}
            </option>
          ))}
        </select>
      </div>

      <FieldProblem id="text-lora-model-problem" problem={problem} />

      <div className="model-info">
        <div className="info-row">
          <span className="info-label">VRAM estimate:</span>
          <span className="info-value">
            ~{vramRequired} GiB for QLoRA (4-bit base), a rough figure
          </span>
        </div>

        <div className={`info-row ${memory.total === undefined ? '' : fits ? 'available' : 'unavailable'}`}>
          <span className="info-label">GPU memory:</span>
          <span className="info-value">
            {memory.total === undefined ? (
              `unknown: ${memory.reason}`
            ) : (
              <>
                {memory.total} GiB in total on GPU {memory.indexes.join(', ')}{' '}
                <span className="status-icon">{fits ? '✓' : '✗'}</span>
              </>
            )}
          </span>
        </div>

        <div className="info-hint">
          ⓘ As shipped, configs/axolotl/qlora_4gpu.yml trains /workspace/models/qwen2.5-14b.
          The last step shows the lines to set for the model chosen here.
        </div>
      </div>

      <div className="button-row">
        <Btn variant="gray" size="sm" onClick={onBack}>
          ← Back
        </Btn>
        <Btn
          variant="cyan"
          size="sm"
          onClick={onNext}
          disabled={!fits}
        >
          Next →
        </Btn>
      </div>
    </div>
  );
}
