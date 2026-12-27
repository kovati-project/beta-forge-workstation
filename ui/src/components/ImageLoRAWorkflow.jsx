import { useState } from 'react';
import { Btn } from './Btn';
import { ProgressIndicator } from './ProgressIndicator';
import { FieldProblem } from './FieldProblem';
import { TrainingHandover } from './TrainingHandover';
import { useStepFocus } from '../hooks/useStepFocus';
import { startTraining, TRAINING_JOBS_SUPPORTED, TRAINING_UNSUPPORTED_NOTICE } from '../utils/trainingAPI';
import {
  BASE_MODELS_IMAGE, IMAGE_LORA_INITIAL, IMAGE_LORA_LIMITS, IMAGE_RESOLUTIONS, TRAINING_PROFILES, fieldProblems,
} from '../utils/trainingConfig';
import { KOHYA_COMMAND, imageRequest, kohyaSettings } from '../utils/trainingHandover';
import './ImageLoRAWorkflow.css';

const STEPS = ['Dataset', 'Annotation', 'Config', 'GPU Assign', 'Launch'];

const NUMBER_FIELDS = [
  { key: 'network_dim', label: 'LoRA Rank:' },
  { key: 'max_train_steps', label: 'Training Steps:' },
];

export function ImageLoRAWorkflow({ onSuccess, onBack }) {
  const [step, setStep] = useState(1);
  // The wizard is only ever opened by choosing its mode, whose button is gone now.
  const stepsRef = useStepFocus(step, { opening: true });
  const [values, setValues] = useState(IMAGE_LORA_INITIAL);
  const change = (patch) => setValues((prev) => ({ ...prev, ...patch }));
  const problems = fieldProblems(values, IMAGE_LORA_LIMITS);
  const usable = Object.keys(problems).length === 0;
  const model = BASE_MODELS_IMAGE.find((m) => m.id === values.base_model);

  const handleNext = () => {
    setStep((prev) => Math.min(STEPS.length, prev + 1));
  };

  const handleStepBack = () => {
    setStep((prev) => Math.max(1, prev - 1));
  };

  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState(null);

  // Launch used to hand the config straight to onSuccess with no API call, which
  // opened a live view for a job that did not exist. It now waits for the backend
  // to confirm a job, and stays disabled while the training API cannot start one.
  const handleLaunch = async () => {
    if (!TRAINING_JOBS_SUPPORTED) return;
    setLaunching(true);
    setError(null);
    try {
      const trainingConfig = imageRequest(values);
      const job = await startTraining(trainingConfig);
      onSuccess?.({ ...trainingConfig, job });
    } catch (err) {
      setError(err.message || 'Failed to start training');
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="image-lora-workflow">
      <ProgressIndicator currentStep={step} totalSteps={STEPS.length} stepNames={STEPS} />

      <div className="workflow-content" ref={stepsRef}>
        {step === 1 && (
          <div className="workflow-step">
            <h2 className="step-header" tabIndex={-1}>DATASET</h2>
            <p style={{ color: 'var(--text3)', fontSize: 'var(--fs-sm)' }}>
              Put the images and their .txt captions in a folder such as
              /data/datasets/images/tagged/10_myconcept/ on this host (10: repeats per epoch).
              This page cannot upload, list or check them.
            </p>
            <div style={{ marginTop: '12px' }}>
              <Btn variant="cyan" size="sm" onClick={handleNext}>
                Continue →
              </Btn>
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="workflow-step">
            <h2 className="step-header" tabIndex={-1}>ANNOTATION (OPTIONAL)</h2>
            <p style={{ color: 'var(--text3)', fontSize: 'var(--fs-sm)' }}>
              Caption images in Label Studio, if this host runs it (Tools page; a host can opt out of it with DISABLED_SERVICES)
            </p>
            <div style={{ marginTop: '12px', display: 'flex', gap: '8px' }}>
              <Btn variant="gray" size="sm" onClick={handleStepBack}>
                ← Back
              </Btn>
              <Btn variant="cyan" size="sm" onClick={handleNext}>
                Continue →
              </Btn>
            </div>
          </div>
        )}

        {step === 3 && (
          <div className="workflow-step">
            <h2 className="step-header" tabIndex={-1}>TRAINING CONFIG</h2>
            <div className="config-fields">
              <div className="config-item">
                <label htmlFor="image-lora-model">Base Model:</label>
                <select id="image-lora-model" value={values.base_model} onChange={(e) => change({ base_model: e.target.value })}>
                  {BASE_MODELS_IMAGE.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                </select>
              </div>
              {NUMBER_FIELDS.map(({ key, label }) => (
                <div className="config-item" key={key}>
                  <label htmlFor={`image-lora-${key}`}>{label}</label>
                  <input
                    id={`image-lora-${key}`}
                    type="number"
                    min={IMAGE_LORA_LIMITS[key][0]}
                    max={IMAGE_LORA_LIMITS[key][1]}
                    value={values[key]}
                    onChange={(e) => change({ [key]: e.target.value })}
                    aria-invalid={problems[key] ? true : undefined}
                    aria-describedby={problems[key] ? `image-lora-${key}-problem` : undefined}
                  />
                  <FieldProblem id={`image-lora-${key}-problem`} problem={problems[key]} />
                </div>
              ))}
              <div className="config-item">
                <label htmlFor="image-lora-learning_rate">Learning Rate:</label>
                <input
                  id="image-lora-learning_rate"
                  type="text"
                  value={values.learning_rate}
                  onChange={(e) => change({ learning_rate: e.target.value })}
                  placeholder="1e-4"
                  aria-invalid={problems.learning_rate ? true : undefined}
                  aria-describedby={problems.learning_rate ? 'image-lora-learning_rate-problem' : undefined}
                />
                <FieldProblem id="image-lora-learning_rate-problem" problem={problems.learning_rate} />
              </div>
              <div className="config-item">
                <label htmlFor="image-lora-resolution">Resolution:</label>
                <select id="image-lora-resolution" value={values.resolution} onChange={(e) => change({ resolution: Number(e.target.value) })}>
                  {IMAGE_RESOLUTIONS.map((r) => <option key={r} value={r}>{r}</option>)}
                </select>
              </div>
            </div>
            <div style={{ marginTop: '12px', display: 'flex', gap: '8px' }}>
              <Btn variant="gray" size="sm" onClick={handleStepBack}>
                ← Back
              </Btn>
              <Btn variant="cyan" size="sm" onClick={handleNext} disabled={!usable}>
                Continue →
              </Btn>
            </div>
          </div>
        )}

        {step === 4 && (
          <div className="workflow-step">
            <h2 className="step-header" tabIndex={-1}>GPU ASSIGNMENT</h2>
            <p style={{ color: 'var(--text3)', fontSize: 'var(--fs-sm)' }}>
              Uses {TRAINING_PROFILES.image.name} (GPU {TRAINING_PROFILES.image.gpus.join('+')}). Only one
              loadout is active at a time, so no inference loadout runs beside it.
            </p>
            <div style={{ marginTop: '12px', display: 'flex', gap: '8px' }}>
              <Btn variant="gray" size="sm" onClick={handleStepBack}>
                ← Back
              </Btn>
              <Btn variant="cyan" size="sm" onClick={handleNext}>
                Continue →
              </Btn>
            </div>
          </div>
        )}

        {step === 5 && (
          <div className="workflow-step">
            <h2 className="step-header" tabIndex={-1}>LAUNCH</h2>
            <div className="summary-box">
              <div>Model: {model.label}</div>
              <div>Rank: {Number(values.network_dim)}</div>
              <div>Steps: {Number(values.max_train_steps)}</div>
              <div>LR: {values.learning_rate.trim()}</div>
              <div>Resolution: {values.resolution}</div>
            </div>
            {kohyaSettings(values) ? (
              <>
                <TrainingHandover title="Settings for configs/kohya/sdxl_lora.toml" code={kohyaSettings(values)}>
                  Set these in that file before you run it. The wizard writes no file and keeps your
                  choices only while this page is open.
                </TrainingHandover>
                <TrainingHandover title="Command to run on this host" code={KOHYA_COMMAND}>
                  With {TRAINING_PROFILES.image.name} active.
                </TrainingHandover>
              </>
            ) : (
              <TrainingHandover title="No config for this model">
                configs/kohya/sdxl_lora.toml and its command are for SDXL. Set {model.label} up in
                the Kohya web UI yourself, with the values above.
              </TrainingHandover>
            )}
            <div style={{ marginTop: '12px', display: 'flex', gap: '8px' }}>
              <Btn variant="gray" size="sm" onClick={handleStepBack}>
                ← Back
              </Btn>
              <Btn
                variant="purple"
                size="sm"
                onClick={handleLaunch}
                busy={launching}
                disabled={!TRAINING_JOBS_SUPPORTED}
              >
                {launching ? 'Starting...' : 'Launch Training'}
              </Btn>
            </div>
            {!TRAINING_JOBS_SUPPORTED && (
              <p className="training-unsupported" role="note" style={{ color: 'var(--amber)', fontSize: 'var(--fs-sm)', marginTop: '8px' }}>
                {TRAINING_UNSUPPORTED_NOTICE}
              </p>
            )}
            {error && (
              <p role="alert" style={{ color: 'var(--red)', fontSize: 'var(--fs-sm)', marginTop: '8px' }}>{error}</p>
            )}
          </div>
        )}
      </div>

      {step === 1 && (
        <button className="workflow-back-btn" onClick={onBack}>
          ← Back to mode selection
        </button>
      )}
    </div>
  );
}
