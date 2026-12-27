import { useState } from 'react';
import { Btn } from './Btn';
import { TrainingHandover } from './TrainingHandover';
import { startTraining, TRAINING_JOBS_SUPPORTED, TRAINING_UNSUPPORTED_NOTICE } from '../utils/trainingAPI';
import { BASE_MODELS_TEXT, TRAINING_PROFILES } from '../utils/trainingConfig';
import { axolotlSettings, textRequest } from '../utils/trainingHandover';
import './TextLoRA5Launch.css';

export function TextLoRA5Launch({ values, onBack, onLaunchSuccess }) {
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState(null);
  const model = BASE_MODELS_TEXT.find((m) => m.id === values.base_model);

  // No /activate call first: switching loadouts stops the running models, and
  // the training API cannot start a job yet (501), so Launch stays disabled.
  const handleLaunch = async () => {
    if (!TRAINING_JOBS_SUPPORTED) return;
    setLaunching(true);
    setError(null);

    try {
      const trainingConfig = textRequest(values);
      const job = await startTraining(trainingConfig);
      // Only a job the backend confirmed opens the live view.
      onLaunchSuccess?.({ ...trainingConfig, job });
    } catch (err) {
      setError(err.message || 'Failed to start training');
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="text-lora-launch">
      <h2 className="launch-header" tabIndex={-1}>READY TO LAUNCH</h2>

      <div className="summary-box">
        <div className="summary-section">
          <div className="summary-label">Model:</div>
          <div className="summary-value">{model.label}</div>
        </div>

        <div className="summary-section">
          <div className="summary-label">Dataset:</div>
          <div className="summary-value">{values.dataset_path}</div>
        </div>

        <div className="summary-section">
          <div className="summary-label">LoRA Config:</div>
          <div className="summary-value">
            r={values.lora_r} α={values.lora_alpha} · LR={values.learning_rate.trim()} ·{' '}
            {Number(values.num_epochs)} {Number(values.num_epochs) === 1 ? 'epoch' : 'epochs'}
          </div>
        </div>

        <div className="summary-section">
          <div className="summary-label">Batch:</div>
          <div className="summary-value">
            micro batch {Number(values.micro_batch_size)} · gradient accumulation{' '}
            {Number(values.gradient_accumulation_steps)}
          </div>
        </div>

        <div className="summary-section">
          {/* The loadout decides the GPUs. A fixed "(all 4, FSDP)" and a made-up
              "~50 min per epoch" estimate were shown here (#288). */}
          <div className="summary-label">Loadout:</div>
          <div className="summary-value">{TRAINING_PROFILES.text.name}</div>
        </div>
      </div>

      <TrainingHandover title="Settings for configs/axolotl/qlora_4gpu.yml" code={axolotlSettings(values)}>
        Set these keys in that file (or the one AXOLOTL_CONFIG names) before you activate the
        loadout, and put the model in the folder base_model names under /data/models/vllm. The
        wizard writes no file and keeps your choices only while this page is open.
      </TrainingHandover>

      {!TRAINING_JOBS_SUPPORTED && (
        <div className="launch-notice" role="note">{TRAINING_UNSUPPORTED_NOTICE}</div>
      )}
      {error && <div className="error-message" role="alert">{error}</div>}

      <div className="button-row">
        <Btn variant="gray" size="sm" onClick={onBack} disabled={launching}>
          ← Back
        </Btn>
        <Btn
          variant="amber"
          size="sm"
          onClick={handleLaunch}
          busy={launching}
          disabled={!TRAINING_JOBS_SUPPORTED}
        >
          {launching ? 'Starting...' : 'Start Training'}
        </Btn>
      </div>
    </div>
  );
}
