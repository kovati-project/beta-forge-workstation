import { useState } from 'react';
import { Btn } from './Btn';
import { startTraining, TRAINING_JOBS_SUPPORTED, TRAINING_UNSUPPORTED_NOTICE } from '../utils/trainingAPI';
import './TextLoRA5Launch.css';

export function TextLoRA5Launch({ onBack, config, onLaunchSuccess }) {
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState(null);

  // No /activate call first: switching loadouts stops the running models, and
  // the training API cannot start a job yet (501), so Launch stays disabled.
  const handleLaunch = async () => {
    if (!TRAINING_JOBS_SUPPORTED) return;
    setLaunching(true);
    setError(null);

    try {
      const trainingConfig = {
        engine: 'axolotl',
        model: config.model,
        dataset_path: config.dataset,
        lora_config: config.lora_config,
      };
      const job = await startTraining(trainingConfig);
      // Only a job the backend confirmed opens the live view.
      onLaunchSuccess?.({ ...trainingConfig, job });
    } catch (err) {
      setError(err.message || 'Failed to start training');
    } finally {
      setLaunching(false);
    }
  };

  // Estimate duration (very rough)
  const estimatedMinutes = (config.lora_config?.epochs || 3) * 50; // ~50 min per epoch
  const hours = Math.floor(estimatedMinutes / 60);
  const minutes = estimatedMinutes % 60;

  return (
    <div className="text-lora-launch">
      <div className="launch-header">READY TO LAUNCH</div>

      <div className="summary-box">
        <div className="summary-section">
          <div className="summary-label">Model:</div>
          <div className="summary-value">{config.model}</div>
        </div>

        <div className="summary-section">
          <div className="summary-label">Dataset:</div>
          <div className="summary-value">{config.dataset}</div>
        </div>

        <div className="summary-section">
          <div className="summary-label">LoRA Config:</div>
          <div className="summary-value">
            r={config.lora_config?.rank} α={config.lora_config?.alpha} · LR=
            {config.lora_config?.lr} · {config.lora_config?.epochs} epochs
          </div>
        </div>

        <div className="summary-section">
          <div className="summary-label">GPU:</div>
          <div className="summary-value">{config.profile} (all 4, FSDP)</div>
        </div>

        <div className="summary-section">
          <div className="summary-label">Est. duration:</div>
          <div className="summary-value">
            ~{hours}h {minutes}m
          </div>
        </div>
      </div>

      {!TRAINING_JOBS_SUPPORTED && (
        <div className="launch-notice" role="note">{TRAINING_UNSUPPORTED_NOTICE}</div>
      )}
      {error && <div className="error-message">{error}</div>}

      <div className="button-row">
        <Btn variant="gray" size="sm" onClick={onBack} disabled={launching}>
          ← Back
        </Btn>
        <Btn
          variant="amber"
          size="sm"
          onClick={handleLaunch}
          disabled={launching || !TRAINING_JOBS_SUPPORTED}
        >
          {launching ? 'Starting...' : 'Start Training'}
        </Btn>
      </div>
    </div>
  );
}
